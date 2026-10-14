from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import groupby, pairwise
from operator import attrgetter

from testbed.arms import DEFAULT_ARM

from .convergence import ConvergenceSummary, derive_convergence
from .observations import (
    InterfaceSample,
    PacketKey,
    PartitionWindow,
    ProcessSample,
    ReceivedPacket,
    ResourceSample,
    RunObservations,
    SentPacket,
)
from .statistics import Distribution, describe, median_of

SECONDS_SHOWN_BEFORE_A_WINDOW = 15
SECONDS_SHOWN_AFTER_A_WINDOW = 30
LARGEST_CREDIBLE_ONE_WAY_DELAY_SECONDS = 1.0


@dataclass(frozen=True)
class Delivery:
    sent: int
    delivered: int

    @property
    def lost(self) -> int:
        return self.sent - self.delivered

    @property
    def delivery_ratio(self) -> float | None:
        if self.sent == 0:
            return None
        return self.delivered / self.sent


@dataclass(frozen=True)
class LossBursts:
    burst_count: int
    longest_burst: int
    lengths: Distribution | None


@dataclass(frozen=True)
class DelayVariation:
    matched_packets: int
    clock_offset_estimate_seconds: float | None
    excess_delay_seconds: Distribution | None
    clock_stepped_during_the_run: bool = False


@dataclass(frozen=True)
class WindowOutcome:
    repetition: int
    target_node: str
    injected_seconds: float
    before: Delivery
    during: Delivery
    after: Delivery
    observed_outage_seconds: float | None
    recovery_seconds: float | None
    delivered_per_second: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class Series:
    seconds: tuple[float, ...]
    values: tuple[float, ...]

    @property
    def is_empty(self) -> bool:
        return not self.values


@dataclass(frozen=True)
class ResourceTimeline:
    node: str
    cpu_busy_fraction: Series
    memory_used_bytes: Series
    storage_used_bytes: Series


@dataclass(frozen=True)
class ImpairmentSpan:
    repetition: int
    target_node: str
    opens_at_seconds: float
    closes_at_seconds: float


@dataclass(frozen=True)
class ProcessCost:
    process: str
    process_count: int
    memory_bytes: Distribution | None


@dataclass(frozen=True)
class MemoryBreakdown:
    node: str
    metric: str
    processes: tuple[ProcessCost, ...]
    node_used_bytes: float | None

    @property
    def attributed_bytes(self) -> float:
        return sum(process.memory_bytes.median for process in self.processes if process.memory_bytes)

    @property
    def unattributed_bytes(self) -> float | None:
        if self.node_used_bytes is None:
            return None
        return max(0.0, self.node_used_bytes - self.attributed_bytes)


@dataclass(frozen=True)
class NodeCost:
    node: str
    intervals: int
    cpu_busy_fraction: Distribution | None
    memory_used_bytes: Distribution | None
    memory_total_bytes: int | None = None
    storage_used_bytes: Distribution | None = None
    storage_total_bytes: int | None = None


@dataclass(frozen=True)
class InterfaceCost:
    node: str
    interface: str
    intervals: int
    sent_bytes_per_second: Distribution | None
    received_bytes_per_second: Distribution | None
    dropped_packets: int


@dataclass(frozen=True)
class RunAnalysis:
    run_id: str
    plan: str
    environment: str
    overall: Delivery
    loss_bursts: LossBursts
    delay_variation: DelayVariation
    windows: tuple[WindowOutcome, ...]
    median_observed_outage_seconds: float | None
    median_recovery_seconds: float | None
    node_costs: tuple[NodeCost, ...]
    interface_costs: tuple[InterfaceCost, ...] = ()
    memory_breakdowns: tuple[MemoryBreakdown, ...] = ()
    resource_timelines: tuple[ResourceTimeline, ...] = ()
    impairment_spans: tuple[ImpairmentSpan, ...] = ()
    convergence: ConvergenceSummary | None = None
    arm: str = DEFAULT_ARM
    protocol: str | None = None


def analyse(observations: RunObservations) -> RunAnalysis:
    delivery_time_of = _delivery_time_by_packet(observations.received)
    ordered_windows = sorted(observations.windows, key=lambda window: window.impaired_at)
    windows = tuple(
        _outcome_for_window(
            window,
            *_quiet_span_around(ordered_windows, position),
            observations.sent,
            delivery_time_of,
        )
        for position, window in enumerate(ordered_windows)
    )

    node_costs = node_costs_in(observations.resources)

    return RunAnalysis(
        run_id=observations.run_id,
        plan=observations.plan,
        environment=observations.environment,
        arm=observations.arm,
        protocol=observations.protocol,
        overall=_delivery_of(observations.sent, delivery_time_of),
        loss_bursts=loss_bursts_in(observations.sent, delivery_time_of),
        delay_variation=delay_variation_of(observations.sent, delivery_time_of),
        windows=windows,
        median_observed_outage_seconds=median_of(window.observed_outage_seconds for window in windows),
        median_recovery_seconds=median_of(window.recovery_seconds for window in windows),
        node_costs=tuple(node_costs),
        interface_costs=tuple(interface_costs_in(observations.interfaces)),
        memory_breakdowns=tuple(memory_breakdowns_in(observations.processes, node_costs)),
        resource_timelines=tuple(resource_timelines_in(observations.resources, observations.started_at)),
        impairment_spans=tuple(
            ImpairmentSpan(
                repetition=window.repetition,
                target_node=window.target_node,
                opens_at_seconds=_seconds_since(window.impaired_at, observations.started_at),
                closes_at_seconds=_seconds_since(window.recovered_at, observations.started_at),
            )
            for window in ordered_windows
        ),
        convergence=derive_convergence(observations),
    )


def memory_breakdowns_in(
    samples: Sequence[ProcessSample], node_costs: Sequence[NodeCost]
) -> list[MemoryBreakdown]:
    used_by_node = {cost.node: cost.memory_used_bytes.median for cost in node_costs if cost.memory_used_bytes}
    return [
        MemoryBreakdown(
            node=node,
            metric=_metric_of(on_this_node),
            processes=tuple(_process_costs_in(on_this_node)),
            node_used_bytes=used_by_node.get(node),
        )
        for node, on_this_node in _by_node(samples)
    ]


def _by_node[Sample: (ResourceSample, ProcessSample)](
    samples: Sequence[Sample],
) -> list[tuple[str, list[Sample]]]:
    ordered = sorted(samples, key=lambda sample: (sample.node, sample.observed_at))
    return [(node, list(group)) for node, group in groupby(ordered, key=attrgetter("node"))]


def _process_costs_in(samples: Sequence[ProcessSample]) -> list[ProcessCost]:
    costs = []
    for process, group in groupby(sorted(samples, key=attrgetter("process")), key=attrgetter("process")):
        seen = list(group)
        costs.append(
            ProcessCost(
                process=process,
                process_count=max(sample.process_count for sample in seen),
                memory_bytes=describe([float(sample.memory_bytes) for sample in seen]),
            )
        )
    return sorted(
        costs, key=lambda cost: cost.memory_bytes.median if cost.memory_bytes else 0.0, reverse=True
    )


def _metric_of(samples: Sequence[ProcessSample]) -> str:
    metrics = {sample.metric for sample in samples}
    if len(metrics) == 1:
        return metrics.pop()
    return "mixed"


def resource_timelines_in(
    resources: Sequence[ResourceSample], started_at: datetime
) -> list[ResourceTimeline]:
    return [
        ResourceTimeline(
            node=node,
            cpu_busy_fraction=_series_from(_cpu_intervals(ordered), started_at),
            memory_used_bytes=_series_from(_memory_points(ordered), started_at),
            storage_used_bytes=_series_from(_storage_points(ordered), started_at),
        )
        for node, ordered in _by_node(resources)
    ]


def _series_from(points: Sequence[tuple[datetime, float]], started_at: datetime) -> Series:
    return Series(
        seconds=tuple(_seconds_since(observed_at, started_at) for observed_at, _ in points),
        values=tuple(value for _, value in points),
    )


def _memory_points(ordered: Sequence[ResourceSample]) -> list[tuple[datetime, float]]:
    return [
        (sample.observed_at, float(sample.memory_total_bytes - sample.memory_available_bytes))
        for sample in ordered
    ]


def _cpu_intervals(ordered: Sequence[ResourceSample]) -> list[tuple[datetime, float]]:
    intervals: list[tuple[datetime, float]] = []
    for earlier, later in pairwise(ordered):
        total = later.cpu_total_jiffies - earlier.cpu_total_jiffies
        busy = later.cpu_busy_jiffies - earlier.cpu_busy_jiffies
        if total > 0 and busy >= 0:
            intervals.append((later.observed_at, busy / total))
    return intervals


def _storage_points(ordered: Sequence[ResourceSample]) -> list[tuple[datetime, float]]:
    return [
        (sample.observed_at, float(sample.storage_total_bytes - sample.storage_free_bytes))
        for sample in ordered
        if sample.storage_total_bytes is not None and sample.storage_free_bytes is not None
    ]


def _seconds_since(moment: datetime, started_at: datetime) -> float:
    return (moment - started_at).total_seconds()


def _delivery_time_by_packet(received: Iterable[ReceivedPacket]) -> dict[PacketKey, datetime]:
    earliest: dict[PacketKey, datetime] = {}
    for packet in received:
        key = packet.key
        if key not in earliest or packet.received_at < earliest[key]:
            earliest[key] = packet.received_at
    return earliest


def _delivery_of(sent: Sequence[SentPacket], delivery_time_of: dict[PacketKey, datetime]) -> Delivery:
    delivered = sum(1 for packet in sent if packet.key in delivery_time_of)
    return Delivery(sent=len(sent), delivered=delivered)


def _quiet_span_around(
    windows: Sequence[PartitionWindow], position: int
) -> tuple[datetime | None, datetime | None]:
    return (
        windows[position - 1].recovered_at if position > 0 else None,
        windows[position + 1].impaired_at if position + 1 < len(windows) else None,
    )


def _outcome_for_window(
    window: PartitionWindow,
    quiet_opens_at: datetime | None,
    quiet_closes_at: datetime | None,
    sent: Sequence[SentPacket],
    delivery_time_of: dict[PacketKey, datetime],
) -> WindowOutcome:
    before = [
        packet
        for packet in sent
        if packet.sent_at < window.impaired_at and (quiet_opens_at is None or packet.sent_at > quiet_opens_at)
    ]
    during = [packet for packet in sent if window.impaired_at <= packet.sent_at <= window.recovered_at]
    after = [
        packet
        for packet in sent
        if packet.sent_at > window.recovered_at
        and (quiet_closes_at is None or packet.sent_at < quiet_closes_at)
    ]

    delivered_before = [packet for packet in before if packet.key in delivery_time_of]
    delivered_after = [packet for packet in after if packet.key in delivery_time_of]
    last_before = max(delivered_before, key=attrgetter("sent_at"), default=None)
    first_after = min(delivered_after, key=attrgetter("sent_at"), default=None)

    return WindowOutcome(
        repetition=window.repetition,
        target_node=window.target_node,
        injected_seconds=window.injected_seconds,
        before=_delivery_of(before, delivery_time_of),
        during=_delivery_of(during, delivery_time_of),
        after=_delivery_of(after, delivery_time_of),
        observed_outage_seconds=(
            None
            if last_before is None or first_after is None
            else (first_after.sent_at - last_before.sent_at).total_seconds()
        ),
        recovery_seconds=(
            None if first_after is None else (first_after.sent_at - window.recovered_at).total_seconds()
        ),
        delivered_per_second=_delivered_per_second(window, sent, delivery_time_of),
    )


def _delivered_per_second(
    window: PartitionWindow,
    sent: Sequence[SentPacket],
    delivery_time_of: dict[PacketKey, datetime],
) -> tuple[tuple[int, int], ...]:
    first_second = -SECONDS_SHOWN_BEFORE_A_WINDOW
    last_second = int(window.injected_seconds) + SECONDS_SHOWN_AFTER_A_WINDOW
    delivered_in_second = dict.fromkeys(range(first_second, last_second + 1), 0)

    for packet in sent:
        if packet.key not in delivery_time_of:
            continue
        offset = math.floor((packet.sent_at - window.impaired_at) / timedelta(seconds=1))
        if offset in delivered_in_second:
            delivered_in_second[offset] += 1

    return tuple(sorted(delivered_in_second.items()))


def loss_bursts_in(sent: Sequence[SentPacket], delivery_time_of: dict[PacketKey, datetime]) -> LossBursts:
    lengths = [
        sum(1 for _ in run)
        for lost, run in groupby(
            sorted(sent, key=attrgetter("key")), key=lambda p: p.key not in delivery_time_of
        )
        if lost
    ]
    return LossBursts(
        burst_count=len(lengths),
        longest_burst=max(lengths, default=0),
        lengths=describe(lengths),
    )


def delay_variation_of(
    sent: Sequence[SentPacket], delivery_time_of: dict[PacketKey, datetime]
) -> DelayVariation:
    apparent_delays = [
        (delivery_time_of[packet.key] - packet.sent_at).total_seconds()
        for packet in sent
        if packet.key in delivery_time_of
    ]

    if not apparent_delays:
        return DelayVariation(
            matched_packets=0, clock_offset_estimate_seconds=None, excess_delay_seconds=None
        )

    smallest = min(apparent_delays)
    excess = [delay - smallest for delay in apparent_delays]
    if max(excess) > LARGEST_CREDIBLE_ONE_WAY_DELAY_SECONDS:
        return DelayVariation(
            matched_packets=len(apparent_delays),
            clock_offset_estimate_seconds=smallest,
            excess_delay_seconds=None,
            clock_stepped_during_the_run=True,
        )

    return DelayVariation(
        matched_packets=len(apparent_delays),
        clock_offset_estimate_seconds=smallest,
        excess_delay_seconds=describe(excess),
    )


def node_costs_in(resources: Sequence[ResourceSample]) -> list[NodeCost]:
    return [
        NodeCost(
            node=node,
            intervals=max(0, len(ordered) - 1),
            cpu_busy_fraction=describe([fraction for _, fraction in _cpu_intervals(ordered)]),
            memory_used_bytes=describe([used for _, used in _memory_points(ordered)]),
            memory_total_bytes=max((sample.memory_total_bytes for sample in ordered), default=None),
            storage_used_bytes=describe([used for _, used in _storage_points(ordered)]),
            storage_total_bytes=max(
                (sample.storage_total_bytes for sample in ordered if sample.storage_total_bytes),
                default=None,
            ),
        )
        for node, ordered in _by_node(resources)
    ]


def interface_costs_in(samples: Sequence[InterfaceSample]) -> list[InterfaceCost]:
    ordered = sorted(samples, key=lambda sample: (sample.node, sample.interface, sample.observed_at))
    costs = []
    for (node, interface), group in groupby(ordered, key=lambda sample: (sample.node, sample.interface)):
        on_this_interface = list(group)
        costs.append(
            InterfaceCost(
                node=node,
                interface=interface,
                intervals=max(0, len(on_this_interface) - 1),
                sent_bytes_per_second=describe(_rates_of(on_this_interface, attrgetter("sent_bytes"))),
                received_bytes_per_second=describe(
                    _rates_of(on_this_interface, attrgetter("received_bytes"))
                ),
                dropped_packets=sum(
                    max(0, _drops(later) - _drops(earlier)) for earlier, later in pairwise(on_this_interface)
                ),
            )
        )
    return costs


def _drops(sample: InterfaceSample) -> int:
    return sample.sent_drops + sample.received_drops


def _rates_of(
    ordered: Sequence[InterfaceSample], counter_of: Callable[[InterfaceSample], int]
) -> list[float]:
    rates: list[float] = []
    for earlier, later in pairwise(ordered):
        seconds = (later.observed_at - earlier.observed_at).total_seconds()
        grew = counter_of(later) - counter_of(earlier)
        if seconds > 0 and grew >= 0:
            rates.append(grew / seconds)
    return rates
