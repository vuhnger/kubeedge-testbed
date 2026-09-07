from __future__ import annotations

from .formatting import (
    UNDEFINED,
    WHAT_THE_STORAGE_NUMBER_MEANS,
    distribution_summary,
    mebibytes,
    median_of,
    number,
    seconds,
)
from .metrics import (
    LARGEST_CREDIBLE_ONE_WAY_DELAY_SECONDS,
    Delivery,
    InterfaceCost,
    MemoryBreakdown,
    NodeCost,
    RunAnalysis,
    WindowOutcome,
)
from .statistics import SMALLEST_SAMPLE_WORTH_SUMMARISING, Distribution


def as_markdown(analysis: RunAnalysis) -> str:
    sections = [
        f"# {analysis.run_id}",
        f"Plan `{analysis.plan}` on `{analysis.environment}`, arm `{analysis.arm}`, "
        f"traffic `{analysis.protocol or 'none'}`.",
        _what_was_measured(analysis),
        _delivery_section(analysis),
        _outage_section(analysis),
        _delay_section(analysis),
        _cost_section(analysis),
        _memory_breakdown_section(analysis),
        _control_traffic_section(analysis),
        _shape_section(analysis),
        _caveats(),
    ]
    return "\n\n".join(section for section in sections if section) + "\n"


def _what_was_measured(analysis: RunAnalysis) -> str:
    nodes = sorted({window.target_node for window in analysis.windows})
    impaired = f", all of them on {', '.join(nodes)}" if nodes else ""
    return "\n".join(
        [
            "## What was measured",
            "",
            "A UDP flow runs from a pod on one edge node to a pod on another, addressed through a "
            "ClusterIP service. Edge nodes in KubeEdge have no kube-proxy, so that service name only "
            "resolves and only reaches the other pod because the EdgeMesh agent proxies it. The flow "
            "is therefore a direct test of whether service-level connectivity survives losing the "
            "link, and every number here is about that one flow.",
            "",
            "The link is cut by replacing the root qdisc on the node's data interface with `netem "
            "loss 100%`, which drops everything in both directions. The node itself owns the deadline "
            "and restores the qdisc when it expires, because the orchestrator cannot reach a node it "
            "has just partitioned.",
            "",
            f"Packets sent: {analysis.overall.sent}. Delivered: {analysis.overall.delivered}. "
            f"Impairments: {len(analysis.windows)}{impaired}.",
        ]
    )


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
    return f"| {scope} | {delivery.sent} | {_delivered_or_none(delivery)} | {delivery.lost} | {shown} |"


def _delivered_or_none(delivery: Delivery) -> str:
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
        f"Median observed outage: {seconds(analysis.median_observed_outage_seconds)}.",
        f"Median recovery after the impairment expired: {seconds(analysis.median_recovery_seconds)}"
        f"{_never_recovered_clause(analysis)}.",
    ]
    return "\n".join(rows)


def _never_recovered_clause(analysis: RunAnalysis) -> str:
    unrecovered = sum(1 for window in analysis.windows if window.recovery_seconds is None)
    if unrecovered == 0:
        return ""
    return (
        f", taken over the impairments delivery recovered from; in {unrecovered} of "
        f"{len(analysis.windows)} it never resumed, and those are not in the median"
    )


def _outage_row(window: WindowOutcome) -> str:
    return (
        f"| {window.repetition} | {window.target_node} | {window.injected_seconds:.1f} | "
        f"{seconds(window.observed_outage_seconds)} | {seconds(window.recovery_seconds)} |"
    )


def _delay_section(analysis: RunAnalysis) -> str:
    variation = analysis.delay_variation
    lines = [
        "## Delay",
        "",
        f"Matched packets: {variation.matched_packets}.",
        f"Smallest observed send-to-receive difference: "
        f"{seconds(variation.clock_offset_estimate_seconds)}. It carries the clock offset "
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
        return "\n".join(
            [
                "## Cost on the nodes",
                "",
                "No node samples were ingested for this run, so CPU and memory are unmeasured "
                "rather than low. Collect the metrics spool from every edge node and ingest it "
                "again before reading any cost claim into this run.",
            ]
        )
    rows = ["## Cost on the nodes", ""]
    for cost in analysis.node_costs:
        rows += [
            f"### {cost.node}",
            f"Intervals: {cost.intervals}.",
            _cpu_line(cost),
            _memory_line(cost),
            _storage_line(cost),
        ]
    return "\n".join(rows)


def _cpu_line(cost: NodeCost) -> str:
    return _distribution_line("CPU busy fraction", cost.cpu_busy_fraction)


def _memory_line(cost: NodeCost) -> str:
    return _distribution_line("Memory used in bytes", cost.memory_used_bytes)


def _storage_line(cost: NodeCost) -> str:
    if cost.storage_used_bytes is None:
        return (
            "Storage used in bytes: unmeasured rather than zero. This run was collected before "
            "the node collector sampled statfs, so nothing can be said about disk here."
        )
    return "\n".join(
        [
            _distribution_line("Storage used in bytes", cost.storage_used_bytes),
            WHAT_THE_STORAGE_NUMBER_MEANS,
        ]
    )


def _memory_breakdown_section(analysis: RunAnalysis) -> str:
    if not analysis.memory_breakdowns:
        return (
            "## Memory per program\n\n"
            "No per-process samples were ingested for this run, so the split between programs is "
            "unmeasured rather than even. Runs collected before the node collector read "
            "/proc/<pid> have node totals only."
        )
    rows = ["## Memory per program", ""]
    for breakdown in analysis.memory_breakdowns:
        rows += [f"### {breakdown.node}", "", *_memory_breakdown_rows(breakdown), ""]
    return "\n".join(rows).rstrip()


def _memory_breakdown_rows(breakdown: MemoryBreakdown) -> list[str]:
    rows = [
        f"Metric: {breakdown.metric}. Attributed to a program: "
        f"{mebibytes(breakdown.attributed_bytes)} MiB. The node reports "
        f"{mebibytes(breakdown.node_used_bytes)} MiB in use, leaving "
        f"{mebibytes(breakdown.unattributed_bytes)} MiB in the kernel, the page cache and tmpfs.",
        "",
        "| program | processes | memory MiB |",
        "| --- | ---: | ---: |",
    ]
    rows += [
        f"| {process.process} | {process.process_count} | {mebibytes(median_of(process.memory_bytes))} |"
        for process in breakdown.processes
    ]
    return rows


def _control_traffic_section(analysis: RunAnalysis) -> str:
    if not analysis.interface_costs:
        return "\n".join(
            [
                "## Traffic on the node interfaces",
                "",
                "No interface samples were ingested for this run, so control traffic is "
                "unmeasured rather than absent.",
            ]
        )

    rows = [
        "## Traffic on the node interfaces",
        "",
        "| node | interface | intervals | sent B/s median | received B/s median | dropped packets |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    rows += [_interface_row(cost) for cost in analysis.interface_costs]
    rows += [
        "",
        "These are whole-interface counters. Separating control traffic from experiment traffic "
        "needs the comparison between an idle run and a loaded one, and between a run with "
        "EdgeMesh and one without, not a finer counter.",
    ]
    return "\n".join(rows)


def _interface_row(cost: InterfaceCost) -> str:
    return (
        f"| {cost.node} | {cost.interface} | {cost.intervals} | "
        f"{number(median_of(cost.sent_bytes_per_second))} | "
        f"{number(median_of(cost.received_bytes_per_second))} | "
        f"{cost.dropped_packets} |"
    )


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
    return f"{label}: {distribution_summary(distribution)}."
