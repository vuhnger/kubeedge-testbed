from __future__ import annotations

from collections.abc import Sequence
from operator import attrgetter
from pathlib import Path

from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from .destination import emptied_for_figures
from .formatting import BYTES_IN_A_MEBIBYTE, UNDEFINED, WHAT_THE_STORAGE_NUMBER_MEANS, median_of
from .metrics import InterfaceCost, MemoryBreakdown, NodeCost, RunAnalysis, WindowOutcome
from .report import as_markdown
from .style import (
    MUTED,
    PARTITION,
    PRIMARY,
    SECONDARY,
    annotate_the_value_axis,
    blank_axes,
    caption,
    grouped_bars,
    muted_legend,
    rows_by_largest_value,
    save,
    series_colour,
)
from .units import (
    BYTES_PER_SECOND,
    MEBIBYTES,
    MEBIBYTES_WHOLE,
    PACKETS_PER_SECOND,
    PER_CENT,
    PER_CENT_HUNDREDTHS,
    PER_CENT_WHOLE,
    SECONDS,
    unit_label,
)

NOT_ATTRIBUTED_TO_A_PROGRAM = "kernel, cache and tmpfs"


def write_figures(analysis: RunAnalysis, destination_directory: Path) -> list[Path]:
    emptied_for_figures(destination_directory)
    written: list[Path] = [
        save(
            delivery_timeline(window),
            destination_directory / f"{analysis.run_id}-timeline-repetition-{window.repetition}.png",
        )
        for window in analysis.windows
    ]
    written += [
        save(draw(analysis), destination_directory / f"{analysis.run_id}-{suffix}.png")
        for suffix, draw, measured in FIGURES
        if measured(analysis)
    ]

    readme = destination_directory / "README.md"
    readme.write_text(as_markdown(analysis))
    written.append(readme)
    return written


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
    phases = []
    for position, window in enumerate(analysis.windows):
        if position == 0:
            phases.append(("baseline", window.before, PRIMARY))
        phases.append((f"link down\n{window.repetition}", window.during, PARTITION))
        after = (
            "tail"
            if position + 1 == len(analysis.windows)
            else f"between\n{window.repetition}-{window.repetition + 1}"
        )
        phases.append((after, window.after, PRIMARY))

    figure, axes = blank_axes()
    _labelled_bars(
        axes,
        [
            (label, None if delivery.delivery_ratio is None else delivery.delivery_ratio * 100, colour)
            for label, delivery, colour in phases
        ],
        PER_CENT,
    )
    annotate_the_value_axis(axes.yaxis, PER_CENT_WHOLE)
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


def cpu_over_time(analysis: RunAnalysis):
    return _resource_over_time(
        analysis,
        series_of="cpu_busy_fraction",
        unit=PER_CENT_WHOLE,
        texts=(
            "CPU busy\n(share of the node's total CPU time)",
            "CPU on the edge nodes through the run",
            (
                "Busy time from each node's own /proc/stat, differenced between consecutive "
                "samples. This is the whole node: edgecore, the EdgeMesh agent, the CNI "
                "and the traffic generator together."
            ),
        ),
    )


def memory_over_time(analysis: RunAnalysis):
    return _resource_over_time(
        analysis,
        series_of="memory_used_bytes",
        unit=MEBIBYTES_WHOLE,
        texts=(
            "memory in use\n(total minus available)",
            "Memory on the edge nodes through the run",
            (
                "Total minus available from each node's own /proc/meminfo, one point per "
                "collector sample. The axis is zoomed to the observed range, so a flat line here "
                f"is a few MiB of drift, not a few hundred.{_installed_memory_clause(analysis.node_costs)}"
            ),
        ),
    )


def storage_over_time(analysis: RunAnalysis):
    installed = _largest_total_clause(
        [cost.storage_total_bytes for cost in analysis.node_costs],
        " The filesystem is {:.0f} MiB in total.",
    )
    return _resource_over_time(
        analysis,
        series_of="storage_used_bytes",
        unit=MEBIBYTES_WHOLE,
        texts=(
            "storage in use\n(size minus free)",
            "Storage on the edge nodes through the run",
            (
                "statfs on the filesystem holding the metrics spool, which on these nodes is the "
                "same overlay that carries the container images, the edgecore metaManager database "
                f"and the EdgeMesh state. {WHAT_THE_STORAGE_NUMBER_MEANS}{installed}"
            ),
        ),
    )


def _resource_over_time(
    analysis: RunAnalysis,
    series_of: str,
    unit: tuple[str, int],
    texts: tuple[str, str, str],
):
    axis_label, title, explanation = texts
    is_a_share = unit[0] == "%"
    scale = 100.0 if is_a_share else 1.0 / BYTES_IN_A_MEBIBYTE
    figure, axes = blank_axes()
    entries: list[tuple[str, float, str]] = []

    for position, timeline in enumerate(analysis.resource_timelines):
        series = getattr(timeline, series_of)
        if series.is_empty:
            continue
        colour = series_colour(position)
        axes.plot(
            series.seconds,
            [value * scale for value in series.values],
            color=colour,
            linewidth=1.4,
            marker="o",
            markersize=2.4,
        )
        entries.append((colour, 1.0, timeline.node))

    for span in analysis.impairment_spans:
        axes.axvspan(span.opens_at_seconds, span.closes_at_seconds, color=PARTITION, alpha=0.12, linewidth=0)
    if analysis.impairment_spans:
        entries.append((PARTITION, 0.12, "link down: netem loss 100%"))

    annotate_the_value_axis(axes.xaxis, SECONDS)
    annotate_the_value_axis(axes.yaxis, unit)
    axes.set_xlabel("time since the run started")
    axes.set_ylabel(axis_label)
    axes.set_title(title)
    if is_a_share:
        axes.set_ylim(bottom=0)
    _legend(axes, entries)
    caption(figure, explanation)
    return figure


def memory_per_program(breakdowns: Sequence[MemoryBreakdown]):
    medians = [
        {
            **{process.process: median_of(process.memory_bytes) or 0.0 for process in breakdown.processes},
            NOT_ATTRIBUTED_TO_A_PROGRAM: breakdown.unattributed_bytes or 0.0,
        }
        for breakdown in breakdowns
    ]
    rows = rows_by_largest_value(pair for on_this_node in medians for pair in on_this_node.items())
    figure, axes = blank_axes(height_inches=1.6 + 0.34 * len(rows) * len(breakdowns))
    grouped_bars(
        axes,
        rows,
        [[on_this_node.get(row, 0.0) / BYTES_IN_A_MEBIBYTE for row in rows] for on_this_node in medians],
        MEBIBYTES,
    )
    axes.set_ylabel("program, by the name the kernel reports")
    axes.set_title("Memory per program on the edge nodes")
    _legend(
        axes,
        [(series_colour(position), 1.0, breakdown.node) for position, breakdown in enumerate(breakdowns)],
    )
    caption(figure, _breakdown_caption(breakdowns))
    return figure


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


def _installed_memory_clause(costs: Sequence[NodeCost]) -> str:
    return _largest_total_clause(
        [cost.memory_total_bytes for cost in costs], " Each node has {:.0f} MiB installed."
    )


def _largest_total_clause(totals: Sequence[int | None], template: str) -> str:
    measured = [total for total in totals if total]
    if not measured:
        return ""
    return template.format(max(measured) / BYTES_IN_A_MEBIBYTE)


def cpu_per_node(costs: Sequence[NodeCost]):
    figure, axes = blank_axes()
    medians = [_scaled(median_of(cost.cpu_busy_fraction), 100) for cost in costs]
    peaks = [
        None if cost.cpu_busy_fraction is None else cost.cpu_busy_fraction.ninety_fifth_percentile * 100
        for cost in costs
    ]

    _labelled_bars(
        axes,
        [(cost.node, median, PRIMARY) for cost, median in zip(costs, medians, strict=True)],
        PER_CENT_HUNDREDTHS,
    )
    whiskered = [
        (position, median, peak)
        for position, (median, peak) in enumerate(zip(medians, peaks, strict=True))
        if median is not None and peak is not None
    ]
    axes.errorbar(
        [position + 0.24 for position, _, _ in whiskered],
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
    annotate_the_value_axis(axes.yaxis, PER_CENT_WHOLE)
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
    bars = [
        (cost.node, _scaled(median_of(cost.memory_used_bytes), 1 / BYTES_IN_A_MEBIBYTE), PRIMARY)
        for cost in costs
    ]

    _labelled_bars(axes, bars, MEBIBYTES_WHOLE)
    annotate_the_value_axis(axes.yaxis, MEBIBYTES_WHOLE)
    axes.set_xlabel("edge node")
    axes.set_ylabel("memory in use\n(total minus available)")
    axes.set_title("Memory on the edge nodes over the whole run")
    _legend(axes, [(PRIMARY, 1.0, "median over the sampling intervals")])
    caption(
        figure,
        "Total minus available from the node's own /proc/meminfo, so it counts everything the "
        f"node is running, not one process.{_installed_memory_clause(costs)}",
    )
    return figure


def traffic_per_interface(costs: Sequence[InterfaceCost]):
    carrying = [cost for cost in costs if _carried_anything(cost)]
    figure, axes = blank_axes()
    labels = [
        f"{cost.node.removeprefix('staging-').removeprefix('exp-')}\n{cost.interface}" for cost in carrying
    ]
    sent = [median_of(cost.sent_bytes_per_second) for cost in carrying]
    received = [median_of(cost.received_bytes_per_second) for cost in carrying]

    positions = range(len(labels))
    for side, values, colour in ((-0.19, sent, PRIMARY), (0.19, received, SECONDARY)):
        _bars(
            axes,
            [(position + side, value, colour) for position, value in zip(positions, values, strict=True)],
            BYTES_PER_SECOND,
            width=0.38,
            only_the_unmeasured=True,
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
    sent = median_of(cost.sent_bytes_per_second)
    received = median_of(cost.received_bytes_per_second)
    if sent is None or received is None:
        return True
    return max(sent, received) > 0


def _labelled_bars(axes, bars: Sequence[tuple[str, float | None, str]], unit: tuple[str, int]) -> None:
    positions = list(range(len(bars)))
    _bars(axes, [(position, value, colour) for position, (_, value, colour) in enumerate(bars)], unit)
    axes.set_xticks(positions)
    axes.set_xticklabels([label for label, _, _ in bars], fontsize=9)
    axes.set_xlim(-0.6, len(bars) - 1 + 0.6)


def _bars(
    axes,
    bars: Sequence[tuple[float, float | None, str]],
    unit: tuple[str, int],
    width: float = 0.42,
    only_the_unmeasured: bool = False,
) -> None:
    measured = [(position, value, colour) for position, value, colour in bars if value is not None]
    axes.bar(
        [position for position, _, _ in measured],
        [value for _, value, _ in measured],
        width=width,
        color=[colour for _, _, colour in measured],
        linewidth=0,
    )
    for position, value, _ in bars:
        if value is not None and only_the_unmeasured:
            continue
        axes.annotate(
            UNDEFINED if value is None else unit_label(value, unit),
            xy=(position, value or 0.0),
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
    handles: list[object] = [
        Patch(facecolor=colour, alpha=opacity, label=label) for colour, opacity, label in entries
    ]
    if whisker_label:
        handles.append(Line2D([0], [0], color=MUTED, linewidth=1, label=whisker_label))

    muted_legend(
        axes,
        handles,
        fontsize=9,
        loc="lower center",
        bbox_to_anchor=(0.5, 1.0),
        ncol=len(handles),
        borderaxespad=0.6,
    )


def _scaled(value: float | None, factor: float) -> float | None:
    return None if value is None else value * factor


def _sampled(series: str):
    return lambda analysis: any(
        not getattr(timeline, series).is_empty for timeline in analysis.resource_timelines
    )


FIGURES = [
    ("delivery-per-phase", delivery_ratio_per_phase, lambda _: True),
    ("cpu-per-node", lambda analysis: cpu_per_node(analysis.node_costs), attrgetter("node_costs")),
    ("memory-per-node", lambda analysis: memory_per_node(analysis.node_costs), attrgetter("node_costs")),
    (
        "memory-per-program",
        lambda analysis: memory_per_program(analysis.memory_breakdowns),
        attrgetter("memory_breakdowns"),
    ),
    ("storage-over-time", storage_over_time, _sampled("storage_used_bytes")),
    ("cpu-over-time", cpu_over_time, _sampled("cpu_busy_fraction")),
    ("memory-over-time", memory_over_time, _sampled("cpu_busy_fraction")),
    (
        "traffic-per-interface",
        lambda analysis: traffic_per_interface(analysis.interface_costs),
        attrgetter("interface_costs"),
    ),
]
