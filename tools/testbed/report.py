from __future__ import annotations

UNDEFINED = "n/a"
BYTES_IN_A_MEBIBYTE = 1024 * 1024
DURING_THE_FAULT = {"partition": "partitioned", "pod-churn": "pod replaced"}


def fmt(value, spec=".6g"):
    return UNDEFINED if value is None else format(value, spec)


def seconds(value):
    return fmt(value, ".3f")


def mebibytes(value):
    return fmt(None if value is None else value / BYTES_IN_A_MEBIBYTE, ".0f")


def table(headers, rows, numeric_from):
    alignment = ["---"] * numeric_from + ["---:"] * (len(headers) - numeric_from)
    return "\n".join(f"| {' | '.join(map(str, cells))} |" for cells in [headers, alignment, *rows])


def _distribution_line(label, d):
    if d is None:
        return f"{label}: {UNDEFINED} (too few samples)."
    return (
        f"{label}: n={d.count}, min {d.minimum:.6g}, median {d.median:.6g}, p95 {d.p95:.6g}, "
        f"p99 {d.p99:.6g}, max {d.maximum:.6g}."
    )


def _delivery_row(scope, delivery):
    sent, delivered = delivery
    ratio = f"{delivered / sent:.4f}" if sent else UNDEFINED
    return scope, sent, delivered if sent else UNDEFINED, sent - delivered, ratio


def _delivery_section(analysis):
    if not analysis.overall[0]:
        return ""
    rows = [_delivery_row("whole run", analysis.overall)]
    for w in analysis.windows:
        rows += [
            _delivery_row(f"repetition {w.repetition}, {phase}", delivery)
            for phase, delivery in (
                ("before", w.before),
                (DURING_THE_FAULT[w.kind], w.during),
                ("after", w.after),
            )
        ]
    return "## Delivery\n\n" + table(("scope", "sent", "delivered", "lost", "delivery ratio"), rows, 1)


def _cost_section(analysis):
    lines = ["## Cost on the nodes", ""] if analysis.node_costs else []
    for cost in analysis.node_costs:
        lines += [
            f"### {cost.node}",
            f"Intervals: {cost.intervals}.",
            _distribution_line("CPU busy fraction", cost.cpu),
            _distribution_line("Memory used in bytes", cost.memory),
            _distribution_line("Storage used in bytes", cost.storage),
        ]
    return "\n".join(lines)


def _memory_section(analysis):
    lines = ["## Memory per program", ""] if analysis.memory_breakdowns else []
    for b in analysis.memory_breakdowns:
        programs = ((name, count, mebibytes(median)) for name, count, median in b.processes)
        lines += [
            f"### {b.node}",
            "",
            f"Metric: {b.metric}. Attributed to a program: {mebibytes(b.attributed)} MiB. The node reports "
            f"{mebibytes(b.node_used)} MiB in use, leaving {mebibytes(b.unattributed)} MiB in the kernel, "
            "the page cache and tmpfs.",
            "",
            table(("program", "processes", "memory MiB"), programs, 1),
            "",
        ]
    return "\n".join(lines).rstrip()


def _interfaces_section(analysis):
    headers = ("node", "interface", "intervals", "sent B/s median", "received B/s median", "dropped packets")
    rows = [
        (c.node, c.interface, c.intervals, fmt(c.sent), fmt(c.received), c.dropped)
        for c in analysis.interface_costs
    ]
    return rows and "## Traffic on the node interfaces\n\n" + table(headers, rows, 2)


def _reconnect_section(analysis):
    convergence = analysis.convergence
    if convergence is None:
        return ""
    headers = (
        "repetition",
        "target",
        "first success s",
        "first correct s",
        "stable s",
        "wrong backend",
        "unknown backend",
    )
    rows = [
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
            table(headers, rows, 2),
            "",
            f"Median first success: {seconds(convergence.first_success)}. "
            f"Median first correct: {seconds(convergence.first_correct)}. "
            f"Median stable: {seconds(convergence.stable)}.",
        ]
    )


def _layers_section(analysis):
    convergence = analysis.convergence
    if convergence is None:
        return ""

    def cell(value, reason):
        if value is not None:
            return seconds(value)
        return UNDEFINED if reason is None else f"{UNDEFINED} ({reason})"

    rows = [
        (layer, cell(sender, reason), cell(target, reason))
        for layer, sender, target, reason in convergence.layers
    ]
    return "## Which layer settled last\n\n" + table(("layer", "sender s", "target s"), rows, 1)


def as_markdown(analysis):
    sections = [
        f"# {analysis.run_id}",
        f"Experiment `{analysis.experiment}`, stack `{analysis.stack}`, traffic `{analysis.traffic}`.",
        _delivery_section(analysis),
        _cost_section(analysis),
        _memory_section(analysis),
        _interfaces_section(analysis),
        _reconnect_section(analysis),
        _layers_section(analysis),
    ]
    return "\n\n".join(section for section in sections if section) + "\n"
