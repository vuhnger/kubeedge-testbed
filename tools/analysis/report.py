from __future__ import annotations

from .convergence import (
    ENDPOINT_VIEW_MAX_AGE_SECONDS,
    STABLE_SUCCESS_RATIO,
    STABLE_WINDOW_SECONDS,
)
from .formatting import (
    UNDEFINED,
    WHAT_THE_STORAGE_NUMBER_MEANS,
    distribution_summary,
    mebibytes,
    median_of,
    number,
    seconds,
    table,
)
from .metrics import (
    LARGEST_CREDIBLE_ONE_WAY_DELAY_SECONDS,
    Delivery,
    NodeCost,
    RunAnalysis,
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
        _correctness_section(analysis),
        _attribution_section(analysis),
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
    deliveries = [("whole run", analysis.overall)]
    for window in analysis.windows:
        deliveries += [
            (f"repetition {window.repetition}, before", window.before),
            (f"repetition {window.repetition}, partitioned", window.during),
            (f"repetition {window.repetition}, after", window.after),
        ]

    bursts = analysis.loss_bursts
    return "\n".join(
        [
            "## Delivery",
            "",
            table(
                ("scope", "sent", "delivered", "lost", "delivery ratio"),
                (_delivery_row(scope, delivery) for scope, delivery in deliveries),
                numeric_from=1,
            ),
            "",
            f"Losses arrived in {bursts.burst_count} bursts, the longest {bursts.longest_burst} packets.",
            _distribution_line("Burst length in packets", bursts.lengths),
        ]
    )


def _delivery_row(scope: str, delivery: Delivery) -> tuple[object, ...]:
    ratio = delivery.delivery_ratio
    shown = UNDEFINED if ratio is None else f"{ratio:.4f}"
    delivered = UNDEFINED if delivery.sent == 0 else delivery.delivered
    return scope, delivery.sent, delivered, delivery.lost, shown


def _outage_section(analysis: RunAnalysis) -> str:
    windows = [
        (
            window.repetition,
            window.target_node,
            f"{window.injected_seconds:.1f}",
            seconds(window.observed_outage_seconds),
            seconds(window.recovery_seconds),
        )
        for window in analysis.windows
    ]
    return "\n".join(
        [
            "## Outage and recovery",
            "",
            table(
                ("repetition", "node", "injected s", "observed outage s", "recovery s"),
                windows,
                numeric_from=2,
            ),
            "",
            f"Median observed outage: {seconds(analysis.median_observed_outage_seconds)}.",
            f"Median recovery after the impairment expired: {seconds(analysis.median_recovery_seconds)}"
            f"{_never_recovered_clause(analysis)}.",
        ]
    )


def _never_recovered_clause(analysis: RunAnalysis) -> str:
    unrecovered = sum(1 for window in analysis.windows if window.recovery_seconds is None)
    if unrecovered == 0:
        return ""
    return (
        f", taken over the impairments delivery recovered from; in {unrecovered} of "
        f"{len(analysis.windows)} it never resumed, and those are not in the median"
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
        return _unmeasured(
            "Cost on the nodes",
            "No node samples were ingested for this run, so CPU and memory are unmeasured "
            "rather than low. Collect the metrics spool from every edge node and ingest it "
            "again before reading any cost claim into this run.",
        )
    rows = ["## Cost on the nodes", ""]
    for cost in analysis.node_costs:
        rows += [
            f"### {cost.node}",
            f"Intervals: {cost.intervals}.",
            _distribution_line("CPU busy fraction", cost.cpu_busy_fraction),
            _distribution_line("Memory used in bytes", cost.memory_used_bytes),
            _storage_line(cost),
        ]
    return "\n".join(rows)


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
        return _unmeasured(
            "Memory per program",
            "No per-process samples were ingested for this run, so the split between programs is "
            "unmeasured rather than even. Runs collected before the node collector read "
            "/proc/<pid> have node totals only.",
        )
    rows = ["## Memory per program", ""]
    for breakdown in analysis.memory_breakdowns:
        rows += [
            f"### {breakdown.node}",
            "",
            f"Metric: {breakdown.metric}. Attributed to a program: "
            f"{mebibytes(breakdown.attributed_bytes)} MiB. The node reports "
            f"{mebibytes(breakdown.node_used_bytes)} MiB in use, leaving "
            f"{mebibytes(breakdown.unattributed_bytes)} MiB in the kernel, the page cache and tmpfs.",
            "",
            table(
                ("program", "processes", "memory MiB"),
                (
                    (process.process, process.process_count, mebibytes(median_of(process.memory_bytes)))
                    for process in breakdown.processes
                ),
                numeric_from=1,
            ),
            "",
        ]
    return "\n".join(rows).rstrip()


def _control_traffic_section(analysis: RunAnalysis) -> str:
    if not analysis.interface_costs:
        return _unmeasured(
            "Traffic on the node interfaces",
            "No interface samples were ingested for this run, so control traffic is "
            "unmeasured rather than absent.",
        )

    interfaces = [
        (
            cost.node,
            cost.interface,
            cost.intervals,
            number(median_of(cost.sent_bytes_per_second)),
            number(median_of(cost.received_bytes_per_second)),
            cost.dropped_packets,
        )
        for cost in analysis.interface_costs
    ]
    return "\n".join(
        [
            "## Traffic on the node interfaces",
            "",
            table(
                (
                    "node",
                    "interface",
                    "intervals",
                    "sent B/s median",
                    "received B/s median",
                    "dropped packets",
                ),
                interfaces,
                numeric_from=2,
            ),
            "",
            "These are whole-interface counters. Separating control traffic from experiment traffic "
            "needs the comparison between an idle run and a loaded one, and between a run with "
            "EdgeMesh and one without, not a finer counter.",
        ]
    )


def _shape_section(analysis: RunAnalysis) -> str:
    if not analysis.windows:
        return ""
    rows = ["## Delivered packets per second around each partition", ""]
    for window in analysis.windows:
        rows.append(f"### repetition {window.repetition}")
        rows.append(
            table(
                ("second relative to the impairment", "delivered"),
                window.delivered_per_second,
                numeric_from=0,
            )
        )
    return "\n".join(rows)


def _correctness_section(analysis: RunAnalysis) -> str:
    convergence = analysis.convergence
    if convergence is None:
        return ""
    ladders = [
        (
            ladder.repetition,
            ladder.target_node,
            seconds(ladder.t_first_success),
            seconds(ladder.t_first_correct),
            seconds(ladder.t_stable),
            ladder.wrong_backend_attempts,
            ladder.unknown_backend_attempts,
        )
        for ladder in convergence.ladders
    ]
    return "\n".join(
        [
            "## Reconnect to a correct answer",
            "",
            table(
                (
                    "repetition",
                    "target",
                    "first success s",
                    "first correct s",
                    "stable s",
                    "wrong backend",
                    "unknown backend",
                ),
                ladders,
                numeric_from=2,
            ),
            "",
            f"Median first success: {seconds(convergence.median_first_success_seconds)}. "
            f"Median first correct: {seconds(convergence.median_first_correct_seconds)}. "
            f"Median stable: {seconds(convergence.median_stable_seconds)}.",
            _correctness_caveats(),
        ]
    )


def _correctness_caveats() -> str:
    return (
        f"A response counts as correct only when it succeeds and the responder's IP is a ready "
        f"endpoint in the sender's own view at the time, so a stale answer from a pod EdgeMesh has "
        f"already dropped is a wrong backend, not a recovery. Stability is the first attempt after "
        f"the last trailing {STABLE_WINDOW_SECONDS:.0f}s window whose success ratio stayed at "
        f"{STABLE_SUCCESS_RATIO:.2f} with no wrong backend, and it is only reported once a further "
        f"{STABLE_WINDOW_SECONDS:.0f}s of attempts confirm it held. An endpoints view older than "
        f"{ENDPOINT_VIEW_MAX_AGE_SECONDS:.0f}s cannot say whether a backend was right, so those "
        f"responses are counted as unknown rather than correct. A success can still land before the "
        f"MetaServer's 3s list deadline has repopulated the endpoints, which is why first success "
        f"leads first correct."
    )


def _attribution_section(analysis: RunAnalysis) -> str:
    convergence = analysis.convergence
    if convergence is None:
        return ""
    layers = [
        (
            layer.layer,
            _settling_cell(layer.sender_seconds, layer.reason),
            _settling_cell(layer.target_seconds, layer.reason),
        )
        for layer in convergence.layer_medians
    ]
    return "\n".join(
        [
            "## Which layer settled last",
            "",
            table(("layer", "sender s", "target s"), layers, numeric_from=1),
            "",
            _attribution_caveats(),
        ]
    )


def _settling_cell(value: float | None, reason: str | None) -> str:
    if value is not None:
        return seconds(value)
    if reason is not None:
        return f"{UNDEFINED} ({reason})"
    return UNDEFINED


def _attribution_caveats() -> str:
    return (
        "Each layer settles at the first sample after recovery that matches every later sample in "
        "the span and carries no error, taken per node and reported for the sender and the target. "
        "Conntrack is scoped to the flows this run touches, and on the sender the reply tuple points "
        "at the EdgeMesh proxy rather than at the responder pod, so the entry that clears is the "
        "proxy's, not an end-to-end path. A layer blanked as "
        "`n/a (clock_stepped_during_the_run)` had its monotonic and wall clocks disagree by more "
        "than a second on that node, which makes every relative time on it untrustworthy."
    )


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


def _unmeasured(title: str, message: str) -> str:
    return f"## {title}\n\n{message}"


def _distribution_line(label: str, distribution: Distribution | None) -> str:
    return f"{label}: {distribution_summary(distribution)}."
