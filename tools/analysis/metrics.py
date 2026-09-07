from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise

from testbed.arms import DEFAULT_ARM

from .observations import (
    InterfaceSample,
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
class QuietSpan:
    opens_at: datetime | None
    closes_at: datetime | None

    def starts_after(self, moment: datetime) -> bool:
        return self.opens_at is None or moment > self.opens_at

    def ends_before(self, moment: datetime) -> bool:
        return self.closes_at is None or moment < self.closes_at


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
    metric: str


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
    arm: str = DEFAULT_ARM


def analyse(observations: RunObservations) -> RunAnalysis:
    delivery_time_of = _delivery_time_by_packet(observations.received)
    ordered_windows = sorted(observations.windows, key=lambda window: window.impaired_at)
    windows = tuple(
        _outcome_for_window(
            window,
            _quiet_span_around(ordered_windows, position),
            observations.sent,
            delivery_time_of,
        )
        for position, window in enumerate(ordered_windows)
    )

    return RunAnalysis(
        run_id=observations.run_id,
        plan=observations.plan,
        environment=observations.environment,
        arm=observations.arm,
        overall=_delivery_of(observations.sent, delivery_time_of),
        loss_bursts=loss_bursts_in(observations.sent, delivery_time_of),
        delay_variation=delay_variation_of(observations.sent, delivery_time_of),
        windows=windows,
        median_observed_outage_seconds=median_of(
            [
                window.observed_outage_seconds
                for window in windows
                if window.observed_outage_seconds is not None
            ]
        ),
        median_recovery_seconds=median_of(
            [window.recovery_seconds for window in windows if window.recovery_seconds is not None]
        ),
        node_costs=tuple(node_costs_in(observations.resources)),
        interface_costs=tuple(interface_costs_in(observations.interfaces)),
        memory_breakdowns=tuple(
            memory_breakdowns_in(observations.processes, node_costs_in(observations.resources))
        ),
        resource_timelines=tuple(resource_timelines_in(observations.resources, observations.started_at)),
        impairment_spans=tuple(_impairment_spans_in(ordered_windows, observations.started_at)),
    )


def memory_breakdowns_in(
    samples: Sequence[ProcessSample], node_costs: Sequence[NodeCost]
) -> list[MemoryBreakdown]:
    used_by_node = {cost.node: cost.memory_used_bytes.median for cost in node_costs if cost.memory_used_bytes}
    breakdowns: list[MemoryBreakdown] = []
    for node in sorted({sample.node for sample in samples}):
        on_this_node = [sample for sample in samples if sample.node == node]
        breakdowns.append(
            MemoryBreakdown(
                node=node,
                metric=_metric_of(on_this_node),
                processes=tuple(_process_costs_in(on_this_node)),
                node_used_bytes=used_by_node.get(node),
            )
        )
    return breakdowns


def _process_costs_in(samples: Sequence[ProcessSample]) -> list[ProcessCost]:
    costs = [
        ProcessCost(
            process=process,
            process_count=max(sample.process_count for sample in seen),
            memory_bytes=describe([float(sample.memory_bytes) for sample in seen]),
            metric=_metric_of(seen),
        )
        for process, seen in _grouped_by_process(samples)
    ]
    return sorted(costs, key=_median_memory_of, reverse=True)


def _grouped_by_process(samples: Sequence[ProcessSample]) -> list[tuple[str, list[ProcessSample]]]:
    grouped: dict[str, list[ProcessSample]] = {}
    for sample in samples:
        grouped.setdefault(sample.process, []).append(sample)
    return sorted(grouped.items())


def _median_memory_of(cost: ProcessCost) -> float:
    return 0.0 if cost.memory_bytes is None else cost.memory_bytes.median


def _metric_of(samples: Sequence[ProcessSample]) -> str:
    metrics = {sample.metric for sample in samples}
    if len(metrics) == 1:
        return metrics.pop()
    return "mixed"


def resource_timelines_in(
    resources: Sequence[ResourceSample], started_at: datetime
) -> list[ResourceTimeline]:
    timelines: list[ResourceTimeline] = []
    for node in sorted({sample.node for sample in resources}):
        ordered = sorted(
            (sample for sample in resources if sample.node == node),
            key=lambda sample: sample.observed_at,
        )
        timelines.append(
            ResourceTimeline(
                node=node,
                cpu_busy_fraction=_cpu_series(ordered, started_at),
                memory_used_bytes=Series(
                    seconds=tuple(_seconds_since(sample.observed_at, started_at) for sample in ordered),
                    values=tuple(
                        float(sample.memory_total_bytes - sample.memory_available_bytes) for sample in ordered
                    ),
                ),
                storage_used_bytes=_storage_series(ordered, started_at),
            )
        )
    return timelines


def _cpu_series(ordered: Sequence[ResourceSample], started_at: datetime) -> Series:
    seconds: list[float] = []
    fractions: list[float] = []
    for earlier, later in pairwise(ordered):
        total = later.cpu_total_jiffies - earlier.cpu_total_jiffies
        busy = later.cpu_busy_jiffies - earlier.cpu_busy_jiffies
        if total > 0 and busy >= 0:
            seconds.append(_seconds_since(later.observed_at, started_at))
            fractions.append(busy / total)
    return Series(seconds=tuple(seconds), values=tuple(fractions))


def _storage_series(ordered: Sequence[ResourceSample], started_at: datetime) -> Series:
    measured = [
        sample
        for sample in ordered
        if sample.storage_total_bytes is not None and sample.storage_free_bytes is not None
    ]
    return Series(
        seconds=tuple(_seconds_since(sample.observed_at, started_at) for sample in measured),
        values=tuple(float(sample.storage_total_bytes - sample.storage_free_bytes) for sample in measured),
    )


def _impairment_spans_in(windows: Sequence[PartitionWindow], started_at: datetime) -> list[ImpairmentSpan]:
    return [
        ImpairmentSpan(
            repetition=window.repetition,
            target_node=window.target_node,
            opens_at_seconds=_seconds_since(window.impaired_at, started_at),
            closes_at_seconds=_seconds_since(window.recovered_at, started_at),
        )
        for window in windows
    ]


def _seconds_since(moment: datetime, started_at: datetime) -> float:
    return (moment - started_at).total_seconds()


def _delivery_time_by_packet(received: Iterable[ReceivedPacket]) -> dict[tuple[int, int], datetime]:
    earliest: dict[tuple[int, int], datetime] = {}
    for packet in received:
        key = (packet.flow, packet.sequence)
        if key not in earliest or packet.received_at < earliest[key]:
            earliest[key] = packet.received_at
    return earliest


def _delivery_of(sent: Sequence[SentPacket], delivery_time_of: dict[tuple[int, int], datetime]) -> Delivery:
    delivered = sum(1 for packet in sent if (packet.flow, packet.sequence) in delivery_time_of)
    return Delivery(sent=len(sent), delivered=delivered)


def _quiet_span_around(windows: Sequence[PartitionWindow], position: int) -> QuietSpan:
    return QuietSpan(
        opens_at=windows[position - 1].recovered_at if position > 0 else None,
        closes_at=windows[position + 1].impaired_at if position + 1 < len(windows) else None,
    )


def _outcome_for_window(
    window: PartitionWindow,
    quiet: QuietSpan,
    sent: Sequence[SentPacket],
    delivery_time_of: dict[tuple[int, int], datetime],
) -> WindowOutcome:
    before = [
        packet
        for packet in sent
        if quiet.starts_after(packet.sent_at) and packet.sent_at < window.impaired_at
    ]
    during = [packet for packet in sent if window.impaired_at <= packet.sent_at <= window.recovered_at]
    after = [
        packet
        for packet in sent
        if packet.sent_at > window.recovered_at and quiet.ends_before(packet.sent_at)
    ]

    return WindowOutcome(
        repetition=window.repetition,
        target_node=window.target_node,
        injected_seconds=window.injected_seconds,
        before=_delivery_of(before, delivery_time_of),
        during=_delivery_of(during, delivery_time_of),
        after=_delivery_of(after, delivery_time_of),
        observed_outage_seconds=_observed_outage_seconds(before, after, delivery_time_of),
        recovery_seconds=_recovery_seconds(window, after, delivery_time_of),
        delivered_per_second=_delivered_per_second(window, sent, delivery_time_of),
    )


def _observed_outage_seconds(
    before: Sequence[SentPacket],
    after: Sequence[SentPacket],
    delivery_time_of: dict[tuple[int, int], datetime],
) -> float | None:
    last_before = _last_delivered(before, delivery_time_of)
    first_after = _first_delivered(after, delivery_time_of)
    if last_before is None or first_after is None:
        return None
    return (first_after.sent_at - last_before.sent_at).total_seconds()


def _recovery_seconds(
    window: PartitionWindow,
    after: Sequence[SentPacket],
    delivery_time_of: dict[tuple[int, int], datetime],
) -> float | None:
    first_after = _first_delivered(after, delivery_time_of)
    if first_after is None:
        return None
    return (first_after.sent_at - window.recovered_at).total_seconds()


def _first_delivered(
    packets: Sequence[SentPacket], delivery_time_of: dict[tuple[int, int], datetime]
) -> SentPacket | None:
    delivered = [packet for packet in packets if (packet.flow, packet.sequence) in delivery_time_of]
    if not delivered:
        return None
    return min(delivered, key=lambda packet: packet.sent_at)


def _last_delivered(
    packets: Sequence[SentPacket], delivery_time_of: dict[tuple[int, int], datetime]
) -> SentPacket | None:
    delivered = [packet for packet in packets if (packet.flow, packet.sequence) in delivery_time_of]
    if not delivered:
        return None
    return max(delivered, key=lambda packet: packet.sent_at)


def _delivered_per_second(
    window: PartitionWindow,
    sent: Sequence[SentPacket],
    delivery_time_of: dict[tuple[int, int], datetime],
) -> tuple[tuple[int, int], ...]:
    first_second = -SECONDS_SHOWN_BEFORE_A_WINDOW
    last_second = int(window.injected_seconds) + SECONDS_SHOWN_AFTER_A_WINDOW
    delivered_in_second = dict.fromkeys(range(first_second, last_second + 1), 0)

    for packet in sent:
        if (packet.flow, packet.sequence) not in delivery_time_of:
            continue
        offset = math.floor((packet.sent_at - window.impaired_at) / timedelta(seconds=1))
        if offset in delivered_in_second:
            delivered_in_second[offset] += 1

    return tuple(sorted(delivered_in_second.items()))


def loss_bursts_in(
    sent: Sequence[SentPacket], delivery_time_of: dict[tuple[int, int], datetime]
) -> LossBursts:
    lengths: list[float] = []
    running = 0

    for packet in sorted(sent, key=lambda packet: (packet.flow, packet.sequence)):
        if (packet.flow, packet.sequence) in delivery_time_of:
            if running:
                lengths.append(running)
            running = 0
            continue
        running += 1

    if running:
        lengths.append(running)

    return LossBursts(
        burst_count=len(lengths),
        longest_burst=int(max(lengths)) if lengths else 0,
        lengths=describe(lengths),
    )


def delay_variation_of(
    sent: Sequence[SentPacket], delivery_time_of: dict[tuple[int, int], datetime]
) -> DelayVariation:
    apparent_delays = [
        (delivery_time_of[(packet.flow, packet.sequence)] - packet.sent_at).total_seconds()
        for packet in sent
        if (packet.flow, packet.sequence) in delivery_time_of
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
    costs: list[NodeCost] = []
    for node in sorted({sample.node for sample in resources}):
        ordered = sorted(
            (sample for sample in resources if sample.node == node),
            key=lambda sample: sample.observed_at,
        )
        costs.append(
            NodeCost(
                node=node,
                intervals=max(0, len(ordered) - 1),
                cpu_busy_fraction=describe(_cpu_busy_fractions(ordered)),
                memory_used_bytes=describe(
                    [float(sample.memory_total_bytes - sample.memory_available_bytes) for sample in ordered]
                ),
                memory_total_bytes=max((sample.memory_total_bytes for sample in ordered), default=None),
                storage_used_bytes=describe(_storage_used_in(ordered)),
                storage_total_bytes=max(
                    (sample.storage_total_bytes for sample in ordered if sample.storage_total_bytes),
                    default=None,
                ),
            )
        )
    return costs


def _storage_used_in(ordered: Sequence[ResourceSample]) -> list[float]:
    return [
        float(sample.storage_total_bytes - sample.storage_free_bytes)
        for sample in ordered
        if sample.storage_total_bytes is not None and sample.storage_free_bytes is not None
    ]


def _cpu_busy_fractions(ordered: Sequence[ResourceSample]) -> list[float]:
    fractions: list[float] = []
    for earlier, later in pairwise(ordered):
        total = later.cpu_total_jiffies - earlier.cpu_total_jiffies
        busy = later.cpu_busy_jiffies - earlier.cpu_busy_jiffies
        if total > 0 and busy >= 0:
            fractions.append(busy / total)
    return fractions


def interface_costs_in(samples: Sequence[InterfaceSample]) -> list[InterfaceCost]:
    costs: list[InterfaceCost] = []
    for node, interface in sorted({(sample.node, sample.interface) for sample in samples}):
        ordered = sorted(
            (sample for sample in samples if sample.node == node and sample.interface == interface),
            key=lambda sample: sample.observed_at,
        )
        costs.append(
            InterfaceCost(
                node=node,
                interface=interface,
                intervals=max(0, len(ordered) - 1),
                sent_bytes_per_second=describe(_rates_of(ordered, lambda sample: sample.sent_bytes)),
                received_bytes_per_second=describe(_rates_of(ordered, lambda sample: sample.received_bytes)),
                dropped_packets=_counter_growth(
                    ordered, lambda sample: sample.sent_drops + sample.received_drops
                ),
            )
        )
    return costs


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


def _counter_growth(ordered: Sequence[InterfaceSample], counter_of: Callable[[InterfaceSample], int]) -> int:
    grown = 0
    for earlier, later in pairwise(ordered):
        grew = counter_of(later) - counter_of(earlier)
        if grew > 0:
            grown += grew
    return grown
