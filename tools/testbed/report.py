from __future__ import annotations

from .metrics import (
    ENDPOINT_VIEW_MAX_AGE_SECONDS,
    STABLE_SUCCESS_RATIO,
    STABLE_WINDOW_SECONDS,
)

UNDEFINED = "n/a"
BYTES_IN_A_MEBIBYTE = 1024 * 1024
DURING_THE_FAULT = {"partition": "partitioned", "pod-churn": "pod replaced"}

WHAT_THE_STORAGE_NUMBER_MEANS = (
    "Read the level, not the slope. The traffic generator writes its own packet log to this same "
    "filesystem, and that log accounts for almost all of the growth inside a run, so the rise is "
    "the instrument rather than a cost KubeEdge or EdgeMesh imposes."
)


def seconds(value):
    return UNDEFINED if value is None else f"{value:.3f}"


def mebibytes(value):
    return UNDEFINED if value is None else f"{value / BYTES_IN_A_MEBIBYTE:.0f}"


def number(value):
    return UNDEFINED if value is None else f"{value:.6g}"


def table(headers, rows, numeric_from=None):
    text_columns = len(headers) if numeric_from is None else numeric_from
    alignment = ["---"] * text_columns + ["---:"] * (len(headers) - text_columns)
    return "\n".join(f"| {' | '.join(map(str, cells))} |" for cells in [headers, alignment, *rows])


def _distribution_line(label, distribution):
    if distribution is None:
        return f"{label}: {UNDEFINED} (too few samples)."
    return (
        f"{label}: n={distribution.count}, min {distribution.minimum:.6g}, "
        f"median {distribution.median:.6g}, p95 {distribution.p95:.6g}, "
        f"p99 {distribution.p99:.6g}, max {distribution.maximum:.6g}."
    )


def _unmeasured(title, message):
    return f"## {title}\n\n{message}"


def as_markdown(analysis):
    sections = [
        f"# {analysis.run_id}",
        f"Experiment `{analysis.experiment}`, stack `{analysis.stack}`, traffic `{analysis.traffic}`.",
        _delivery_section(analysis),
        _cost_section(analysis),
        _memory_breakdown_section(analysis),
        _control_traffic_section(analysis),
        _correctness_section(analysis),
        _attribution_section(analysis),
    ]
    return "\n\n".join(section for section in sections if section) + "\n"


def _delivery_row(scope, delivery):
    sent, delivered = delivery
    ratio = f"{delivered / sent:.4f}" if sent else UNDEFINED
    return scope, sent, delivered if sent else UNDEFINED, sent - delivered, ratio


def _delivery_section(analysis):
    if not analysis.overall[0]:
        return ""
    deliveries = [("whole run", analysis.overall)]
    for window in analysis.windows:
        deliveries += [
            (f"repetition {window.repetition}, before", window.before),
            (f"repetition {window.repetition}, {DURING_THE_FAULT[window.kind]}", window.during),
            (f"repetition {window.repetition}, after", window.after),
        ]
    return "\n".join(
        [
            "## Delivery",
            "",
            table(
                ("scope", "sent", "delivered", "lost", "delivery ratio"),
                (_delivery_row(scope, delivery) for scope, delivery in deliveries),
                numeric_from=1,
            ),
        ]
    )


def _storage_line(cost):
    if cost.storage is None:
        return (
            "Storage used in bytes: unmeasured rather than zero. This run was collected before "
            "the node collector sampled statfs, so nothing can be said about disk here."
        )
    return "\n".join(
        [_distribution_line("Storage used in bytes", cost.storage), WHAT_THE_STORAGE_NUMBER_MEANS]
    )


def _cost_section(analysis):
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
            _distribution_line("CPU busy fraction", cost.cpu),
            _distribution_line("Memory used in bytes", cost.memory),
            _storage_line(cost),
        ]
    return "\n".join(rows)


def _memory_breakdown_section(analysis):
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
            f"{mebibytes(breakdown.attributed)} MiB. The node reports "
            f"{mebibytes(breakdown.node_used)} MiB in use, leaving "
            f"{mebibytes(breakdown.unattributed)} MiB in the kernel, the page cache and tmpfs.",
            "",
            table(
                ("program", "processes", "memory MiB"),
                ((name, count, mebibytes(median)) for name, count, median in breakdown.processes),
                numeric_from=1,
            ),
            "",
        ]
    return "\n".join(rows).rstrip()


def _control_traffic_section(analysis):
    if not analysis.interface_costs:
        return _unmeasured(
            "Traffic on the node interfaces",
            "No interface samples were ingested for this run, so control traffic is "
            "unmeasured rather than absent.",
        )
    interfaces = [
        (cost.node, cost.interface, cost.intervals, number(cost.sent), number(cost.received), cost.dropped)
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


def _correctness_section(analysis):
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
            ladder.wrong,
            ladder.unknown,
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
            f"Median first success: {seconds(convergence.first_success)}. "
            f"Median first correct: {seconds(convergence.first_correct)}. "
            f"Median stable: {seconds(convergence.stable)}.",
            "A response counts as correct only when it succeeds and the responder's IP is a ready "
            "endpoint in the sender's own view at the time, so a stale answer from a pod EdgeMesh has "
            "already dropped is a wrong backend, not a recovery. Stability is the first attempt after "
            f"the last trailing {STABLE_WINDOW_SECONDS:.0f}s window whose success ratio stayed at "
            f"{STABLE_SUCCESS_RATIO:.2f} with no wrong backend, and it is only reported once a further "
            f"{STABLE_WINDOW_SECONDS:.0f}s of attempts confirm it held. An endpoints view older than "
            f"{ENDPOINT_VIEW_MAX_AGE_SECONDS:.0f}s cannot say whether a backend was right, so those "
            "responses are counted as unknown rather than correct. A success can still land before the "
            "MetaServer's 3s list deadline has repopulated the endpoints, which is why first success "
            "leads first correct.",
        ]
    )


def _settling_cell(value, reason):
    if value is not None:
        return seconds(value)
    return UNDEFINED if reason is None else f"{UNDEFINED} ({reason})"


def _attribution_section(analysis):
    convergence = analysis.convergence
    if convergence is None:
        return ""
    layers = [
        (layer, _settling_cell(sender, reason), _settling_cell(target, reason))
        for layer, sender, target, reason in convergence.layers
    ]
    return "\n".join(
        [
            "## Which layer settled last",
            "",
            table(("layer", "sender s", "target s"), layers, numeric_from=1),
            "",
            "Each layer settles at the first sample after recovery that matches every later sample in "
            "the span and carries no error, taken per node and reported for the sender and the target. "
            "Conntrack is scoped to the flows this run touches, and on the sender the reply tuple points "
            "at the EdgeMesh proxy rather than at the responder pod, so the entry that clears is the "
            "proxy's, not an end-to-end path. A layer blanked as "
            "`n/a (clock_stepped_during_the_run)` had its monotonic and wall clocks disagree by more "
            "than a second on that node, which makes every relative time on it untrustworthy.",
        ]
    )
