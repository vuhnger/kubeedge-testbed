from __future__ import annotations

from .metrics import (
    LARGEST_CREDIBLE_ONE_WAY_DELAY_SECONDS,
    Delivery,
    NodeCost,
    RunAnalysis,
    WindowOutcome,
)
from .statistics import SMALLEST_SAMPLE_WORTH_SUMMARISING, Distribution

UNDEFINED = "n/a"


def as_markdown(analysis: RunAnalysis) -> str:
    sections = [
        f"# {analysis.run_id}",
        f"Plan `{analysis.plan}` on `{analysis.environment}`.",
        _delivery_section(analysis),
        _outage_section(analysis),
        _delay_section(analysis),
        _cost_section(analysis),
        _shape_section(analysis),
        _caveats(),
    ]
    return "\n\n".join(section for section in sections if section) + "\n"


def _delivery_section(analysis: RunAnalysis) -> str:
    rows = [
        "## Delivery",
        "",
        "| scope | sent | delivered | lost | delivery ratio |",
        "| --- | ---: | ---: | ---: | ---: |",
        _delivery_row("whole run", analysis.overall),
    ]
    for window in analysis.windows:
        rows.append(_delivery_row(f"repetition {window.repetition}, before", window.before))
        rows.append(_delivery_row(f"repetition {window.repetition}, partitioned", window.during))
        rows.append(_delivery_row(f"repetition {window.repetition}, after", window.after))

    bursts = analysis.loss_bursts
    rows += [
        "",
        f"Losses arrived in {bursts.burst_count} bursts, the longest {bursts.longest_burst} packets.",
        _distribution_line("Burst length in packets", bursts.lengths),
    ]
    return "\n".join(rows)


def _delivery_row(scope: str, delivery: Delivery) -> str:
    ratio = delivery.delivery_ratio
    shown = UNDEFINED if ratio is None else f"{ratio:.4f}"
    return f"| {scope} | {delivery.sent} | {delivered_or_none(delivery)} | {delivery.lost} | {shown} |"


def delivered_or_none(delivery: Delivery) -> str:
    return UNDEFINED if delivery.sent == 0 else str(delivery.delivered)


def _outage_section(analysis: RunAnalysis) -> str:
    rows = [
        "## Outage and recovery",
        "",
        "| repetition | node | injected s | observed outage s | recovery s |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    rows += [_outage_row(window) for window in analysis.windows]
    rows += [
        "",
        f"Median observed outage: {_seconds(analysis.median_observed_outage_seconds)}.",
        f"Median recovery after the impairment expired: {_seconds(analysis.median_recovery_seconds)}.",
    ]
    return "\n".join(rows)


def _outage_row(window: WindowOutcome) -> str:
    return (
        f"| {window.repetition} | {window.target_node} | {window.injected_seconds:.1f} | "
        f"{_seconds(window.observed_outage_seconds)} | {_seconds(window.recovery_seconds)} |"
    )


def _delay_section(analysis: RunAnalysis) -> str:
    variation = analysis.delay_variation
    lines = [
        "## Delay",
        "",
        f"Matched packets: {variation.matched_packets}.",
        f"Smallest observed send-to-receive difference: "
        f"{_seconds(variation.clock_offset_estimate_seconds)}. It carries the clock offset "
        "between the two nodes and is not a one-way delay.",
    ]

    if variation.clock_stepped_during_the_run:
        lines.append(
            "No delay is reported for this run. The spread between the earliest and the latest "
            f"apparent delay exceeds {LARGEST_CREDIBLE_ONE_WAY_DELAY_SECONDS:.0f}s, which no path "
            "in this testbed can produce, so one of the two clocks was stepped while the run was "
            "in flight. Delivery and outage still hold, because they are decided by sequence "
            "number rather than by time."
        )
        return "\n".join(lines)

    lines.append(
        _distribution_line("Delay above that smallest difference, in seconds", variation.excess_delay_seconds)
    )
    return "\n".join(lines)


def _cost_section(analysis: RunAnalysis) -> str:
    if not analysis.node_costs:
        return ""
    rows = ["## Cost on the nodes", ""]
    for cost in analysis.node_costs:
        rows += [f"### {cost.node}", f"Intervals: {cost.intervals}.", _cpu_line(cost), _memory_line(cost)]
    return "\n".join(rows)


def _cpu_line(cost: NodeCost) -> str:
    return _distribution_line("CPU busy fraction", cost.cpu_busy_fraction)


def _memory_line(cost: NodeCost) -> str:
    return _distribution_line("Memory used in bytes", cost.memory_used_bytes)


def _shape_section(analysis: RunAnalysis) -> str:
    if not analysis.windows:
        return ""
    rows = ["## Delivered packets per second around each partition", ""]
    for window in analysis.windows:
        rows.append(f"### repetition {window.repetition}")
        rows.append("| second relative to the impairment | delivered |")
        rows.append("| ---: | ---: |")
        rows += [f"| {offset} | {delivered} |" for offset, delivered in window.delivered_per_second]
    return "\n".join(rows)


def _caveats() -> str:
    return "\n".join(
        [
            "## How to read this",
            "",
            "Packets are matched by flow and sequence number, never by timestamp, because the "
            "two nodes do not share a clock. Every packet is assigned to a phase by when its "
            "sender emitted it.",
            "",
            f"A distribution is only summarised when it holds at least "
            f"{SMALLEST_SAMPLE_WORTH_SUMMARISING} values; anything smaller is reported as "
            f"`{UNDEFINED}` rather than as a number that looks like a result.",
            "",
            "Percentiles use the nearest-rank definition. Medians are reported instead of means "
            "because delay and recovery are heavy-tailed, and a mean hides a bimodal recovery.",
            "",
            f"A delivery ratio of `{UNDEFINED}` means nothing was sent in that phase. It does "
            "not mean nothing arrived.",
        ]
    )


def _distribution_line(label: str, distribution: Distribution | None) -> str:
    if distribution is None:
        return f"{label}: {UNDEFINED} (too few samples)."
    return (
        f"{label}: n={distribution.count}, min {distribution.minimum:.6g}, "
        f"median {distribution.median:.6g}, p95 {distribution.ninety_fifth_percentile:.6g}, "
        f"p99 {distribution.ninety_ninth_percentile:.6g}, max {distribution.maximum:.6g}."
    )


def _seconds(value: float | None) -> str:
    return UNDEFINED if value is None else f"{value:.3f}"
