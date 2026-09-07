from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .destination import emptied_for_figures
from .formatting import BYTES_IN_A_MEBIBYTE, WHAT_THE_STORAGE_NUMBER_MEANS
from .metrics import (
    ImpairmentSpan,
    InterfaceCost,
    MemoryBreakdown,
    NodeCost,
    ResourceTimeline,
    RunAnalysis,
    Series,
    WindowOutcome,
)
from .statistics import Distribution
from .style import (
    MUTED,
    PARTITION,
    PRIMARY,
    SECONDARY,
    SERIES_COLOURS,
    annotate_the_value_axis,
    blank_axes,
    caption,
    hide_the_value_axis,
    label_bar_ends,
    save,
)
from .units import (
    BYTES_PER_SECOND,
    MEBIBYTES,
    PACKETS_PER_SECOND,
    PER_CENT,
    SECONDS,
    Unit,
)

BAR_HALF_WIDTH = 0.19
NOT_MEASURED = "n/a"
BAR_WIDTH = 0.42
BAR_MARGIN = 0.6
WHISKER_OFFSET_FROM_THE_BAR = 0.24
NOT_ATTRIBUTED_TO_A_PROGRAM = "kernel, cache and tmpfs"


@dataclass(frozen=True)
class ResourceView:
    series_of: Callable[[ResourceTimeline], Series]
    scale: float
    unit: Unit
    axis_label: str
    title: str
    caption: str
    starts_at_zero: bool


@dataclass(frozen=True)
class Bars:
    labels: Sequence[str]
    values: Sequence[float | None]
    colours: Sequence[str]


def write_figures(analysis: RunAnalysis, destination_directory: Path) -> list[Path]:
    emptied_for_figures(destination_directory)
    written: list[Path] = [
        save(
            delivery_timeline(window),
            destination_directory / f"{analysis.run_id}-timeline-repetition-{window.repetition}.png",
        )
        for window in analysis.windows
    ]

    written.append(
        save(
            delivery_ratio_per_phase(analysis),
            destination_directory / f"{analysis.run_id}-delivery-per-phase.png",
        )
    )

    if analysis.node_costs:
        written.append(
            save(
                cpu_per_node(analysis.node_costs),
                destination_directory / f"{analysis.run_id}-cpu-per-node.png",
            )
        )
        written.append(
            save(
                memory_per_node(analysis.node_costs),
                destination_directory / f"{analysis.run_id}-memory-per-node.png",
            )
        )

    if analysis.memory_breakdowns:
        written.append(
            save(
                memory_per_program(analysis.memory_breakdowns),
                destination_directory / f"{analysis.run_id}-memory-per-program.png",
            )
        )

    if any(not timeline.storage_used_bytes.is_empty for timeline in analysis.resource_timelines):
        written.append(
            save(
                storage_over_time(analysis),
                destination_directory / f"{analysis.run_id}-storage-over-time.png",
            )
        )

    if any(not timeline.cpu_busy_fraction.is_empty for timeline in analysis.resource_timelines):
        written.append(
            save(
                cpu_over_time(analysis),
                destination_directory / f"{analysis.run_id}-cpu-over-time.png",
            )
        )
        written.append(
            save(
                memory_over_time(analysis),
                destination_directory / f"{analysis.run_id}-memory-over-time.png",
            )
        )

    if analysis.interface_costs:
        written.append(
            save(
                traffic_per_interface(analysis.interface_costs),
                destination_directory / f"{analysis.run_id}-traffic-per-interface.png",
            )
        )

    written.append(_write_context(analysis, destination_directory / "README.md"))
    return written


def _write_context(analysis: RunAnalysis, destination: Path) -> Path:
    destination.write_text(context_of(analysis))
    return destination


def context_of(analysis: RunAnalysis) -> str:
    nodes = sorted({window.target_node for window in analysis.windows})
    lines = [
        f"# {analysis.run_id}",
        "",
        f"Plan `{analysis.plan}` on the `{analysis.environment}` testbed, arm `{analysis.arm}`, "
        f"traffic `{analysis.protocol or 'none'}`.",
        "",
        "## What was measured",
        "",
        "A UDP flow runs from a pod on one edge node to a pod on another, addressed through a "
        "ClusterIP service. Edge nodes in KubeEdge have no kube-proxy, so that service name only "
        "resolves and only reaches the other pod because the EdgeMesh agent proxies it. The flow "
        "is therefore a direct test of whether service-level connectivity survives losing the "
        "link, and every figure here is about that one flow.",
        "",
        "The link is cut by replacing the root qdisc on the node's data interface with `netem "
        "loss 100%`, which drops everything in both directions. The node itself owns the deadline "
        "and restores the qdisc when it expires, because the orchestrator cannot reach a node it "
        "has just partitioned.",
        "",
        f"Packets sent: {analysis.overall.sent}. Delivered: {analysis.overall.delivered}. "
        f"Impairments: {len(analysis.windows)}" + (f", all of them on {', '.join(nodes)}." if nodes else "."),
        "",
        "## How to read the figures",
        "",
        "A packet counts as delivered when the receiver logged its flow and sequence number. "
        "Nothing is matched on a timestamp, because the two nodes do not share a clock. Every "
        "packet belongs to the phase its sender emitted it in.",
        "",
        "`timeline-repetition-N.png` is the one to read first: it shows the flow arriving second "
        "by second around one impairment, so the gap between the link returning and the traffic "
        "returning is visible directly.",
        "",
        "`delivery-per-phase.png` is the same story as one number per span of the run. "
        "`cpu-per-node.png` and `memory-per-node.png` are what the stack costs while it does "
        "this, and `traffic-per-interface.png` separates the payload from what the tunnel and "
        "the control channel add to it.",
        "",
        "A value shown as `n/a` means undefined, never zero: either nothing was sent in that "
        "span, or the sample was too small to summarise honestly.",
        "",
    ]
    return "\n".join(lines)


def delivery_timeline(window: WindowOutcome):
    figure, axes = blank_axes()
    offsets = [offset for offset, _ in window.delivered_per_second]
    delivered = [count for _, count in window.delivered_per_second]

    axes.axvspan(0, window.injected_seconds, color=PARTITION, alpha=0.12, linewidth=0)
    axes.bar(offsets, delivered, width=0.85, color=PRIMARY, linewidth=0)
    annotate_the_value_axis(axes.xaxis, SECONDS)
    annotate_the_value_axis(axes.yaxis, PACKETS_PER_SECOND)
    axes.set_xlabel("time relative to the start of the impairment")
    axes.set_ylabel("packets arriving at the receiver")
    axes.set_title(
        f"Repetition {window.repetition}: {window.injected_seconds:.0f}s link loss on {window.target_node}"
    )
    _legend(
        axes,
        [
            (PRIMARY, 1.0, "packets delivered, matched by sequence number"),
            (PARTITION, 0.12, f"link down: netem loss 100% for {window.injected_seconds:.0f}s"),
        ],
    )
    caption(figure, _timeline_caption(window))
    return figure


def _timeline_caption(window: WindowOutcome) -> str:
    resumed = (
        "delivery never resumed inside the window shown"
        if window.recovery_seconds is None
        else f"delivery resumed {window.recovery_seconds:.1f}s after the link came back"
    )
    return (
        f"A steady UDP flow runs from one edge pod to another through a ClusterIP service that "
        f"EdgeMesh proxies. The shaded span is the {window.injected_seconds:.0f}s where all "
        f"traffic on the node's data interface was dropped; {resumed}."
    )


def delivery_ratio_per_phase(analysis: RunAnalysis):
    labels: list[str] = []
    values: list[float | None] = []
    colours: list[str] = []

    def add(label: str, delivery, colour: str) -> None:
        ratio = delivery.delivery_ratio
        labels.append(label)
        values.append(None if ratio is None else ratio * 100)
        colours.append(colour)

    for position, window in enumerate(analysis.windows):
        if position == 0:
            add("baseline", window.before, PRIMARY)
        add(f"link down\n{window.repetition}", window.during, PARTITION)
        add(_span_after(window, position, len(analysis.windows)), window.after, PRIMARY)

    figure, axes = blank_axes()
    _labelled_bars(axes, Bars(labels, values, colours), PER_CENT)
    annotate_the_value_axis(axes.yaxis, PER_CENT.rounded_to(0))
    axes.set_xlabel("span of the run, in chronological order")
    axes.set_ylabel("packets delivered\n(share of the packets sent in that span)")
    axes.set_ylim(0, 108)
    axes.set_title("Delivery in every span of the run, in order")
    _legend(
        axes,
        [
            (PRIMARY, 1.0, "link up"),
            (PARTITION, 1.0, "link down: netem loss 100%"),
        ],
    )
    caption(
        figure,
        "One bar per span between impairments, left to right in time. A span reaching 100% means "
        "every packet the sender emitted in it arrived. A link-up span below 100% is time the "
        "service spent recovering, not time the link was down.",
    )
    return figure


def _span_after(window: WindowOutcome, position: int, total: int) -> str:
    if position + 1 == total:
        return "tail"
    return f"between\n{window.repetition}-{window.repetition + 1}"


def cpu_over_time(analysis: RunAnalysis):
    return _resource_over_time(
        analysis,
        ResourceView(
            series_of=lambda timeline: timeline.cpu_busy_fraction,
            scale=100.0,
            unit=PER_CENT.rounded_to(0),
            axis_label="CPU busy\n(share of the node's total CPU time)",
            title="CPU on the edge nodes through the run",
            starts_at_zero=True,
            caption=(
                "Busy time from each node's own /proc/stat, differenced between consecutive "
                "samples. This is the whole node: edgecore, the EdgeMesh agent, the CNI "
                "and the traffic generator together."
            ),
        ),
    )


def memory_over_time(analysis: RunAnalysis):
    return _resource_over_time(
        analysis,
        ResourceView(
            series_of=lambda timeline: timeline.memory_used_bytes,
            scale=1.0 / BYTES_IN_A_MEBIBYTE,
            unit=MEBIBYTES.rounded_to(0),
            axis_label="memory in use\n(total minus available)",
            title="Memory on the edge nodes through the run",
            starts_at_zero=False,
            caption=(
                "Total minus available from each node's own /proc/meminfo, one point per "
                "collector sample. The axis is zoomed to the observed range, so a flat line here "
                f"is a few MiB of drift, not a few hundred.{_installed_memory_clause(analysis)}"
            ),
        ),
    )


def _resource_over_time(analysis: RunAnalysis, view: ResourceView):
    figure, axes = blank_axes()
    colours = SERIES_COLOURS
    entries: list[tuple[str, float, str]] = []

    for position, timeline in enumerate(analysis.resource_timelines):
        series = view.series_of(timeline)
        if series.is_empty:
            continue
        colour = colours[position % len(colours)]
        _plot_series(axes, series, view.scale, colour)
        entries.append((colour, 1.0, timeline.node))

    _shade_impairments(axes, analysis.impairment_spans)
    if analysis.impairment_spans:
        entries.append((PARTITION, 0.12, "link down: netem loss 100%"))

    annotate_the_value_axis(axes.xaxis, SECONDS)
    annotate_the_value_axis(axes.yaxis, view.unit)
    axes.set_xlabel("time since the run started")
    axes.set_ylabel(view.axis_label)
    axes.set_title(view.title)
    if view.starts_at_zero:
        axes.set_ylim(bottom=0)
    _legend(axes, entries)
    caption(figure, view.caption)
    return figure


def memory_per_program(breakdowns: Sequence[MemoryBreakdown]):
    rows = _rows_across(breakdowns)
    figure, axes = blank_axes(height_inches=1.6 + 0.34 * len(rows) * len(breakdowns))
    colours = SERIES_COLOURS
    bar_height = 0.8 / len(breakdowns)

    for position, breakdown in enumerate(breakdowns):
        offsets = [index + (position - (len(breakdowns) - 1) / 2) * bar_height for index in range(len(rows))]
        measured = [_mebibytes_for(breakdown, row) for row in rows]
        axes.barh(
            offsets,
            measured,
            height=bar_height,
            color=colours[position % len(colours)],
            linewidth=0,
        )
        label_bar_ends(axes, offsets, measured, MEBIBYTES)

    axes.set_yticks(range(len(rows)))
    axes.set_yticklabels(rows, fontsize=9)
    axes.invert_yaxis()
    hide_the_value_axis(axes)
    axes.set_ylabel("program, by the name the kernel reports")
    axes.set_title("Memory per program on the edge nodes")
    _legend(
        axes,
        [
            (colours[position % len(colours)], 1.0, breakdown.node)
            for position, breakdown in enumerate(breakdowns)
        ],
    )
    caption(figure, _breakdown_caption(breakdowns))
    return figure


def _rows_across(breakdowns: Sequence[MemoryBreakdown]) -> list[str]:
    largest: dict[str, float] = {}
    for breakdown in breakdowns:
        for process in breakdown.processes:
            median = 0.0 if process.memory_bytes is None else process.memory_bytes.median
            largest[process.process] = max(largest.get(process.process, 0.0), median)
        largest[NOT_ATTRIBUTED_TO_A_PROGRAM] = max(
            largest.get(NOT_ATTRIBUTED_TO_A_PROGRAM, 0.0), breakdown.unattributed_bytes or 0.0
        )
    return sorted(largest, key=lambda process: largest[process], reverse=True)


def _mebibytes_for(breakdown: MemoryBreakdown, row: str) -> float:
    if row == NOT_ATTRIBUTED_TO_A_PROGRAM:
        return (breakdown.unattributed_bytes or 0.0) / BYTES_IN_A_MEBIBYTE
    for process in breakdown.processes:
        if process.process == row and process.memory_bytes:
            return process.memory_bytes.median / BYTES_IN_A_MEBIBYTE
    return 0.0


def _breakdown_caption(breakdowns: Sequence[MemoryBreakdown]) -> str:
    metrics = {breakdown.metric for breakdown in breakdowns}
    explained = (
        "Proportional set size, so a page shared between processes is split between them and the "
        "bars can be added up."
        if metrics == {"pss"}
        else "Resident set size, so a page shared between processes is counted in each of them and "
        "the bars add up to more than the node is using."
    )
    return (
        f"Median over the samples of the run, one bar per program name. {explained} The "
        f"'{NOT_ATTRIBUTED_TO_A_PROGRAM}' row is the node's own used memory minus everything the "
        "processes account for, which is kernel memory, page cache and tmpfs."
    )


def storage_over_time(analysis: RunAnalysis):
    return _resource_over_time(
        analysis,
        ResourceView(
            series_of=lambda timeline: timeline.storage_used_bytes,
            scale=1.0 / BYTES_IN_A_MEBIBYTE,
            unit=MEBIBYTES.rounded_to(0),
            axis_label="storage in use\n(size minus free)",
            title="Storage on the edge nodes through the run",
            caption=(
                "statfs on the filesystem holding the metrics spool, which on these nodes is the "
                "same overlay that carries the container images, the edgecore metaManager database "
                f"and the EdgeMesh state. {WHAT_THE_STORAGE_NUMBER_MEANS}"
                f"{_installed_storage_clause(analysis)}"
            ),
            starts_at_zero=False,
        ),
    )


def _installed_storage_clause(analysis: RunAnalysis) -> str:
    totals = {cost.storage_total_bytes for cost in analysis.node_costs if cost.storage_total_bytes}
    if not totals:
        return ""
    return f" The filesystem is {max(totals) / BYTES_IN_A_MEBIBYTE:.0f} MiB in total."


def _installed_memory_clause(analysis: RunAnalysis) -> str:
    totals = {cost.memory_total_bytes for cost in analysis.node_costs if cost.memory_total_bytes}
    if not totals:
        return ""
    return f" Each node has {max(totals) / BYTES_IN_A_MEBIBYTE:.0f} MiB installed."


def _plot_series(axes, series: Series, scale: float, colour: str) -> None:
    axes.plot(
        series.seconds,
        [value * scale for value in series.values],
        color=colour,
        linewidth=1.4,
        marker="o",
        markersize=2.4,
    )


def _shade_impairments(axes, spans: Sequence[ImpairmentSpan]) -> None:
    for span in spans:
        axes.axvspan(
            span.opens_at_seconds,
            span.closes_at_seconds,
            color=PARTITION,
            alpha=0.12,
            linewidth=0,
        )


def cpu_per_node(costs: Sequence[NodeCost]):
    figure, axes = blank_axes()
    labels = [cost.node for cost in costs]
    medians = [_scaled(_median_of(cost.cpu_busy_fraction), 100) for cost in costs]
    peaks = [_scaled(_ninety_fifth_of(cost.cpu_busy_fraction), 100) for cost in costs]

    _labelled_bars(axes, Bars(labels, medians, [PRIMARY] * len(labels)), PER_CENT.rounded_to(2))
    whiskered = [
        (position, median, peak)
        for position, (median, peak) in enumerate(zip(medians, peaks, strict=True))
        if median is not None and peak is not None
    ]
    axes.errorbar(
        [position + WHISKER_OFFSET_FROM_THE_BAR for position, _, _ in whiskered],
        [median for _, median, _ in whiskered],
        yerr=[
            [0] * len(whiskered),
            [max(0.0, peak - median) for _, median, peak in whiskered],
        ],
        fmt="none",
        ecolor=MUTED,
        capsize=4,
        linewidth=1,
    )
    annotate_the_value_axis(axes.yaxis, PER_CENT.rounded_to(0))
    axes.set_xlabel("edge node")
    axes.set_ylabel("CPU busy\n(share of the node's total CPU time)")
    axes.set_title("CPU on the edge nodes over the whole run")
    _legend(
        axes,
        [(PRIMARY, 1.0, "median over the sampling intervals")],
        whisker_label="95th percentile",
    )
    caption(
        figure,
        "Busy time from the node's own /proc/stat, differenced between consecutive samples. This "
        "is the whole node, so it includes edgecore, the EdgeMesh agent, the CNI and the traffic "
        "generator together.",
    )
    return figure


def memory_per_node(costs: Sequence[NodeCost]):
    figure, axes = blank_axes()
    labels = [cost.node for cost in costs]
    values = [_scaled(_median_of(cost.memory_used_bytes), 1 / BYTES_IN_A_MEBIBYTE) for cost in costs]

    _labelled_bars(axes, Bars(labels, values, [PRIMARY] * len(labels)), MEBIBYTES.rounded_to(0))
    annotate_the_value_axis(axes.yaxis, MEBIBYTES.rounded_to(0))
    axes.set_xlabel("edge node")
    axes.set_ylabel("memory in use\n(total minus available)")
    axes.set_title("Memory on the edge nodes over the whole run")
    _legend(axes, [(PRIMARY, 1.0, "median over the sampling intervals")])
    caption(
        figure,
        _memory_caption(costs),
    )
    return figure


def _memory_caption(costs: Sequence[NodeCost]) -> str:
    totals = {cost.memory_total_bytes for cost in costs if cost.memory_total_bytes}
    installed = f" Each node has {max(totals) / BYTES_IN_A_MEBIBYTE:.0f} MiB installed." if totals else ""
    return (
        "Total minus available from the node's own /proc/meminfo, so it counts everything the "
        f"node is running, not one process.{installed}"
    )


def traffic_per_interface(costs: Sequence[InterfaceCost]):
    carrying = [cost for cost in costs if _carried_anything(cost)]
    figure, axes = blank_axes()
    labels = [f"{_short(cost.node)}\n{cost.interface}" for cost in carrying]
    sent = [_median_of(cost.sent_bytes_per_second) for cost in carrying]
    received = [_median_of(cost.received_bytes_per_second) for cost in carrying]

    positions = range(len(labels))
    _bars_or_not_measured(
        axes,
        [position - BAR_HALF_WIDTH for position in positions],
        sent,
        width=BAR_HALF_WIDTH * 2,
        colour=PRIMARY,
    )
    _bars_or_not_measured(
        axes,
        [position + BAR_HALF_WIDTH for position in positions],
        received,
        width=BAR_HALF_WIDTH * 2,
        colour=SECONDARY,
    )
    axes.set_xticks(list(positions))
    axes.set_xticklabels(labels, fontsize=9)
    annotate_the_value_axis(axes.yaxis, BYTES_PER_SECOND)
    axes.set_xlabel("node and network interface")
    axes.set_ylabel("throughput")
    axes.set_title("Traffic on every interface that carried anything")
    _legend(
        axes,
        [
            (PRIMARY, 1.0, "sent by the node, median"),
            (SECONDARY, 1.0, "received by the node, median"),
        ],
    )
    caption(
        figure,
        "Byte counters from the node's own /proc/net/dev. cni0 carries the pod payload as the "
        "application sent it; eth0 carries the same payload wrapped in the EdgeMesh tunnel plus "
        "the KubeEdge control channel, so the difference between them is the overhead.",
    )
    return figure


def _carried_anything(cost: InterfaceCost) -> bool:
    sent = _median_of(cost.sent_bytes_per_second)
    received = _median_of(cost.received_bytes_per_second)
    if sent is None or received is None:
        return True
    return max(sent, received) > 0


def _labelled_bars(axes, bars: Bars, unit: Unit) -> None:
    positions = range(len(bars.labels))
    measured = [
        (position, value) for position, value in zip(positions, bars.values, strict=True) if value is not None
    ]
    axes.bar(
        [position for position, _ in measured],
        [value for _, value in measured],
        width=BAR_WIDTH,
        color=[bars.colours[position] for position, _ in measured],
        linewidth=0,
    )
    axes.set_xticks(list(positions))
    axes.set_xticklabels(bars.labels, fontsize=9)
    axes.set_xlim(-BAR_MARGIN, len(bars.labels) - 1 + BAR_MARGIN)
    for position, value in zip(positions, bars.values, strict=True):
        axes.annotate(
            NOT_MEASURED if value is None else unit.label(value),
            xy=(position, value or 0.0),
            xytext=(0, 3),
            textcoords="offset points",
            ha="center",
            fontsize=9,
            color=MUTED,
            fontfamily="monospace",
        )


def _bars_or_not_measured(
    axes, positions: Sequence[float], values: Sequence[float | None], width: float, colour: str
) -> None:
    measured = [
        (position, value) for position, value in zip(positions, values, strict=True) if value is not None
    ]
    axes.bar(
        [position for position, _ in measured],
        [value for _, value in measured],
        width=width,
        color=colour,
        linewidth=0,
    )
    for position, value in zip(positions, values, strict=True):
        if value is not None:
            continue
        axes.annotate(
            NOT_MEASURED,
            xy=(position, 0.0),
            xytext=(0, 3),
            textcoords="offset points",
            ha="center",
            fontsize=9,
            color=MUTED,
            fontfamily="monospace",
        )


def _legend(
    axes,
    entries: Sequence[tuple[str, float, str]],
    whisker_label: str | None = None,
) -> None:
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    handles: list[object] = [
        Patch(facecolor=colour, alpha=opacity, label=label) for colour, opacity, label in entries
    ]
    if whisker_label:
        handles.append(Line2D([0], [0], color=MUTED, linewidth=1, label=whisker_label))

    legend = axes.legend(
        handles=handles,
        loc="lower center",
        bbox_to_anchor=(0.5, 1.0),
        ncol=len(handles),
        frameon=False,
        fontsize=9,
        borderaxespad=0.6,
    )
    for entry in legend.get_texts():
        entry.set_color(MUTED)


def _median_of(distribution: Distribution | None) -> float | None:
    return None if distribution is None else distribution.median


def _ninety_fifth_of(distribution: Distribution | None) -> float | None:
    return None if distribution is None else distribution.ninety_fifth_percentile


def _scaled(value: float | None, factor: float) -> float | None:
    return None if value is None else value * factor


def _short(node: str) -> str:
    return node.removeprefix("staging-").removeprefix("exp-")
