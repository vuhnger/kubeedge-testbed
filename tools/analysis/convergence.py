from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from .observations import PartitionWindow, ProbeAttempt, RunObservations, StateSample
from .statistics import median_of

STABLE_WINDOW_SECONDS = 10.0
STABLE_SUCCESS_RATIO = 0.99
SMALLEST_WINDOW_WORTH_JUDGING = 20
ENDPOINT_VIEW_MAX_AGE_SECONDS = 5.0
LARGEST_CREDIBLE_CLOCK_DRIFT_SECONDS = 1.0

SUCCESS = "success"

DNS_LAYER = "dns"
ENDPOINTS_LAYER = "endpoints"
MESH_LAYER = "mesh"
CONNTRACK_LAYER = "conntrack"
SETTLING_LAYERS = (DNS_LAYER, ENDPOINTS_LAYER, MESH_LAYER, CONNTRACK_LAYER)

LISTED = "listed"
UNLISTED_AT_THE_TIME = "unlisted-at-the-time"
NEVER_AN_ENDPOINT = "never-an-endpoint"
UNKNOWN = "unknown"
WRONG_BACKEND_STATUSES = frozenset({UNLISTED_AT_THE_TIME, NEVER_AN_ENDPOINT})

CLOCK_STEPPED_DURING_THE_RUN = "clock_stepped_during_the_run"

LayerKey = tuple[object, ...]


@dataclass(frozen=True)
class LayerSettling:
    layer: str
    sender_seconds: float | None
    target_seconds: float | None
    sender_blanked_reason: str | None
    target_blanked_reason: str | None


@dataclass(frozen=True)
class AttributionLadder:
    repetition: int
    target_node: str
    sender_node: str | None
    t_first_success: float | None
    t_first_correct: float | None
    t_stable: float | None
    wrong_backend_attempts: int
    unknown_backend_attempts: int
    blanked_reason: str | None
    layers: tuple[LayerSettling, ...]
    success_ratio_per_second: tuple[tuple[int, float | None], ...]

    def layer(self, name: str) -> LayerSettling | None:
        return next((settling for settling in self.layers if settling.layer == name), None)


@dataclass(frozen=True)
class LayerMedian:
    layer: str
    sender_seconds: float | None
    target_seconds: float | None
    reason: str | None


@dataclass(frozen=True)
class ConvergenceSummary:
    ladders: tuple[AttributionLadder, ...]
    median_first_success_seconds: float | None
    median_first_correct_seconds: float | None
    median_stable_seconds: float | None
    layer_medians: tuple[LayerMedian, ...]


@dataclass(frozen=True)
class _Span:
    recovered_at: datetime
    closes_at: datetime

    def holds(self, moment: datetime) -> bool:
        return self.recovered_at < moment <= self.closes_at


@dataclass(frozen=True)
class _Derivation:
    observations: RunObservations
    sender_node: str | None
    endpoint_view: EndpointView
    probe_clock_stepped: bool
    state_stepped_nodes: frozenset[str]


class EndpointView:
    def __init__(self, sender_node: str | None, states: Sequence[StateSample]) -> None:
        self._on_the_sender = sorted(
            (sample for sample in states if sample.layer == ENDPOINTS_LAYER and sample.node == sender_node),
            key=lambda sample: sample.observed_at,
        )
        self._pods_ever_an_endpoint = {
            address.pod
            for sample in states
            if sample.layer == ENDPOINTS_LAYER
            for address in sample.endpoint_addresses
            if address.pod
        }

    def ready_ips_visible_to_the_sender_at(self, moment: datetime) -> frozenset[str] | None:
        fresh: StateSample | None = None
        for sample in self._on_the_sender:
            if sample.observed_at <= moment:
                fresh = sample
            else:
                break
        if fresh is None:
            return None
        if (moment - fresh.observed_at).total_seconds() > ENDPOINT_VIEW_MAX_AGE_SECONDS:
            return None
        return frozenset(
            address.address for address in fresh.endpoint_addresses if address.ready and address.address
        )

    def has_ever_listed(self, pod: str | None) -> bool:
        return pod in self._pods_ever_an_endpoint


def responder_status_of(attempt: ProbeAttempt, endpoint_view: EndpointView) -> str:
    if not attempt.responder.ip:
        return UNKNOWN
    ready_now = endpoint_view.ready_ips_visible_to_the_sender_at(attempt.sent_at)
    if ready_now is not None and attempt.responder.ip in ready_now:
        return LISTED
    if not endpoint_view.has_ever_listed(attempt.responder.pod):
        return NEVER_AN_ENDPOINT
    if ready_now is not None:
        return UNLISTED_AT_THE_TIME
    return UNKNOWN


def is_correct(attempt: ProbeAttempt, endpoint_view: EndpointView) -> bool:
    return attempt.outcome == SUCCESS and responder_status_of(attempt, endpoint_view) == LISTED


def derive_convergence(observations: RunObservations) -> ConvergenceSummary | None:
    if not observations.windows or (not observations.attempts and not observations.states):
        return None

    ordered_windows = sorted(observations.windows, key=lambda window: window.impaired_at)
    sender_node = _sender_node(observations.attempts)
    derivation = _Derivation(
        observations=observations,
        sender_node=sender_node,
        endpoint_view=EndpointView(sender_node, observations.states),
        probe_clock_stepped=_probe_clock_stepped(observations),
        state_stepped_nodes=_state_nodes_whose_clock_stepped(observations),
    )

    ladders = tuple(
        _ladder_for(derivation, window, _span_for(ordered_windows, position, observations))
        for position, window in enumerate(ordered_windows)
    )

    return ConvergenceSummary(
        ladders=ladders,
        median_first_success_seconds=median_of(
            [ladder.t_first_success for ladder in ladders if ladder.t_first_success is not None]
        ),
        median_first_correct_seconds=median_of(
            [ladder.t_first_correct for ladder in ladders if ladder.t_first_correct is not None]
        ),
        median_stable_seconds=median_of(
            [ladder.t_stable for ladder in ladders if ladder.t_stable is not None]
        ),
        layer_medians=tuple(_layer_median(layer, ladders) for layer in SETTLING_LAYERS),
    )


def _sender_node(attempts: Sequence[ProbeAttempt]) -> str | None:
    if not attempts:
        return None
    return Counter(attempt.node for attempt in attempts).most_common(1)[0][0]


def _span_for(windows: Sequence[PartitionWindow], position: int, observations: RunObservations) -> _Span:
    if position + 1 < len(windows):
        closes_at = windows[position + 1].impaired_at
    else:
        closes_at = _last_moment_of(observations)
    return _Span(recovered_at=windows[position].recovered_at, closes_at=closes_at)


def _last_moment_of(observations: RunObservations) -> datetime:
    moments = [attempt.sent_at for attempt in observations.attempts]
    moments += [sample.observed_at for sample in observations.states]
    return max(moments)


def _ladder_for(derivation: _Derivation, window: PartitionWindow, span: _Span) -> AttributionLadder:
    endpoint_view = derivation.endpoint_view
    sender_attempts = sorted(
        (attempt for attempt in derivation.observations.attempts if attempt.node == derivation.sender_node),
        key=lambda attempt: attempt.sent_at,
    )
    sender_stepped = derivation.probe_clock_stepped

    first_success = _first_after(span, sender_attempts, lambda attempt: attempt.outcome == SUCCESS)
    first_correct = _first_after(span, sender_attempts, lambda attempt: is_correct(attempt, endpoint_view))
    stable = _t_stable(sender_attempts, span, endpoint_view)

    post_successes = [
        attempt for attempt in sender_attempts if span.holds(attempt.sent_at) and attempt.outcome == SUCCESS
    ]

    return AttributionLadder(
        repetition=window.repetition,
        target_node=window.target_node,
        sender_node=derivation.sender_node,
        t_first_success=None if sender_stepped else first_success,
        t_first_correct=None if sender_stepped else first_correct,
        t_stable=None if sender_stepped else stable,
        wrong_backend_attempts=sum(
            1
            for attempt in post_successes
            if responder_status_of(attempt, endpoint_view) in WRONG_BACKEND_STATUSES
        ),
        unknown_backend_attempts=sum(
            1 for attempt in post_successes if responder_status_of(attempt, endpoint_view) == UNKNOWN
        ),
        blanked_reason=CLOCK_STEPPED_DURING_THE_RUN if sender_stepped else None,
        layers=tuple(_layer_settling(derivation, layer, window, span) for layer in SETTLING_LAYERS),
        success_ratio_per_second=success_ratio_per_second(sender_attempts, span.recovered_at, span.closes_at),
    )


def _first_after(
    span: _Span, attempts: Sequence[ProbeAttempt], matches: Callable[[ProbeAttempt], bool]
) -> float | None:
    for attempt in attempts:
        if span.holds(attempt.sent_at) and matches(attempt):
            return (attempt.sent_at - span.recovered_at).total_seconds()
    return None


def _t_stable(attempts: Sequence[ProbeAttempt], span: _Span, endpoint_view: EndpointView) -> float | None:
    post = [attempt for attempt in attempts if span.recovered_at <= attempt.sent_at <= span.closes_at]
    judged_any = False
    last_bad_edge: datetime | None = None

    for edge in post:
        window_opens_at = edge.sent_at - timedelta(seconds=STABLE_WINDOW_SECONDS)
        window = [attempt for attempt in attempts if window_opens_at <= attempt.sent_at <= edge.sent_at]
        if len(window) < SMALLEST_WINDOW_WORTH_JUDGING:
            continue
        judged_any = True
        if _window_is_bad(window, endpoint_view):
            last_bad_edge = edge.sent_at

    if not judged_any:
        return None

    first_good = _first_attempt_after(attempts, span.recovered_at, last_bad_edge)
    if first_good is None:
        return None

    following = [attempt for attempt in attempts if first_good.sent_at <= attempt.sent_at <= span.closes_at]
    if (following[-1].sent_at - first_good.sent_at).total_seconds() < STABLE_WINDOW_SECONDS:
        return None
    return (first_good.sent_at - span.recovered_at).total_seconds()


def _first_attempt_after(
    attempts: Sequence[ProbeAttempt], recovered_at: datetime, edge: datetime | None
) -> ProbeAttempt | None:
    threshold = recovered_at if edge is None else edge
    for attempt in attempts:
        if attempt.sent_at > threshold:
            return attempt
    return None


def _window_is_bad(window: Sequence[ProbeAttempt], endpoint_view: EndpointView) -> bool:
    successes = sum(1 for attempt in window if attempt.outcome == SUCCESS)
    if successes / len(window) < STABLE_SUCCESS_RATIO:
        return True
    return any(responder_status_of(attempt, endpoint_view) in WRONG_BACKEND_STATUSES for attempt in window)


def success_ratio_per_second(
    attempts: Sequence[ProbeAttempt], recovered_at: datetime, span_end: datetime
) -> tuple[tuple[int, float | None], ...]:
    outcomes_by_second: dict[int, list[bool]] = {}
    for attempt in attempts:
        if attempt.sent_at > span_end:
            continue
        second = math.floor((attempt.sent_at - recovered_at).total_seconds())
        outcomes_by_second.setdefault(second, []).append(attempt.outcome == SUCCESS)
    return tuple(
        (second, (sum(outcomes) / len(outcomes)) if outcomes else None)
        for second, outcomes in sorted(outcomes_by_second.items())
    )


def _layer_settling(
    derivation: _Derivation, layer: str, window: PartitionWindow, span: _Span
) -> LayerSettling:
    sender_seconds, sender_reason = _settled_on_node(derivation, layer, derivation.sender_node, span)
    target_seconds, target_reason = _settled_on_node(derivation, layer, window.target_node, span)
    return LayerSettling(
        layer=layer,
        sender_seconds=sender_seconds,
        target_seconds=target_seconds,
        sender_blanked_reason=sender_reason,
        target_blanked_reason=target_reason,
    )


def _settled_on_node(
    derivation: _Derivation, layer: str, node: str | None, span: _Span
) -> tuple[float | None, str | None]:
    if node is None:
        return None, None
    if node in derivation.state_stepped_nodes:
        return None, CLOCK_STEPPED_DURING_THE_RUN
    samples = sorted(
        (
            sample
            for sample in derivation.observations.states
            if sample.layer == layer and sample.node == node and span.holds(sample.observed_at)
        ),
        key=lambda sample: sample.observed_at,
    )
    return _settles_at(samples, span, _KEY_OF_LAYER[layer]), None


def _settles_at(
    samples: Sequence[StateSample], span: _Span, key: Callable[[StateSample], LayerKey]
) -> float | None:
    if not samples:
        return None
    settled = key(samples[-1])
    first_of_stable_tail: StateSample | None = None
    for sample in reversed(samples):
        if sample.error_class or key(sample) != settled:
            break
        first_of_stable_tail = sample
    if first_of_stable_tail is None:
        return None
    return (first_of_stable_tail.observed_at - span.recovered_at).total_seconds()


def _dns_key(sample: StateSample) -> LayerKey:
    return tuple(sorted(answer.address for answer in sample.dns_answers if answer.address))


def _endpoints_key(sample: StateSample) -> LayerKey:
    return tuple(
        sorted(address.address for address in sample.endpoint_addresses if address.ready and address.address)
    )


def _mesh_key(sample: StateSample) -> LayerKey:
    return tuple(sorted((peer.peer, peer.direction) for peer in sample.mesh_peers if peer.retransmits == 0))


def _conntrack_key(sample: StateSample) -> LayerKey:
    return tuple(
        sorted(
            (
                entry.original_source,
                entry.original_source_port,
                entry.original_destination,
                entry.original_destination_port,
            )
            for entry in sample.conntrack_entries
            if entry.unreplied
        )
    )


_KEY_OF_LAYER: dict[str, Callable[[StateSample], LayerKey]] = {
    DNS_LAYER: _dns_key,
    ENDPOINTS_LAYER: _endpoints_key,
    MESH_LAYER: _mesh_key,
    CONNTRACK_LAYER: _conntrack_key,
}


def _layer_median(layer: str, ladders: Sequence[AttributionLadder]) -> LayerMedian:
    settlings = [ladder.layer(layer) for ladder in ladders]
    present = [settling for settling in settlings if settling is not None]
    reasons = {settling.sender_blanked_reason for settling in present if settling.sender_blanked_reason} | {
        settling.target_blanked_reason for settling in present if settling.target_blanked_reason
    }
    return LayerMedian(
        layer=layer,
        sender_seconds=median_of(
            [settling.sender_seconds for settling in present if settling.sender_seconds is not None]
        ),
        target_seconds=median_of(
            [settling.target_seconds for settling in present if settling.target_seconds is not None]
        ),
        reason=next(iter(reasons)) if reasons else None,
    )


def _probe_clock_stepped(observations: RunObservations) -> bool:
    offsets = [
        _offset_seconds(attempt.sent_at, attempt.monotonic_millis)
        for attempt in observations.attempts
    ]
    return _offsets_stepped(offsets)


def _state_nodes_whose_clock_stepped(observations: RunObservations) -> frozenset[str]:
    offsets_by_node: dict[str, list[float]] = {}
    for sample in observations.states:
        offsets_by_node.setdefault(sample.node, []).append(
            _offset_seconds(sample.observed_at, sample.monotonic_millis)
        )
    return frozenset(node for node, offsets in offsets_by_node.items() if _offsets_stepped(offsets))


def _offsets_stepped(offsets: Sequence[float]) -> bool:
    if not offsets:
        return False
    return max(offsets) - min(offsets) > LARGEST_CREDIBLE_CLOCK_DRIFT_SECONDS


def _offset_seconds(moment: datetime, monotonic_millis: int) -> float:
    return moment.timestamp() - monotonic_millis / 1000.0
