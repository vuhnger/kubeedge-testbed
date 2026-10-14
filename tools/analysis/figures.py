from __future__ import annotations

import textwrap
from functools import partial
from pathlib import Path

import matplotlib
from matplotlib import font_manager, pyplot
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter, MaxNLocator

from .report import BYTES_IN_A_MEBIBYTE, UNDEFINED, WHAT_THE_STORAGE_NUMBER_MEANS, as_markdown

matplotlib.use("Agg")

INK = "#101418"
MUTED = "#6b7280"
RULE = "#e8eaee"
SERIES_COLOURS = ("#4f46e5", "#0891b2", "#db2777")
PRIMARY, SECONDARY = SERIES_COLOURS[:2]
PARTITION = "#f59e0b"

PER_CENT = ("%", 1)
PER_CENT_WHOLE = ("%", 0)
PER_CENT_HUNDREDTHS = ("%", 2)
MEBIBYTES = ("MiB", 1)
MEBIBYTES_WHOLE = ("MiB", 0)
BYTES_PER_SECOND = ("B/s", 0)
PACKETS_PER_SECOND = ("pkt/s", 0)
SECONDS = ("s", 0)

FONTS = Path(__file__).resolve().parents[2] / "assets" / "fonts"


class DestinationRefused(OSError):
    pass


def emptied_for_figures(directory):
    directory.mkdir(parents=True, exist_ok=True)
    entries = sorted(directory.iterdir())
    for entry in entries:
        if not (entry.is_file() and entry.suffix in {".png", ".svg", ".md", ".json"}):
            raise DestinationRefused(
                f"{directory} holds {entry.name}, which is not something the figures wrote, so it is "
                "not emptied. Point --into at a directory that only holds generated output, or move "
                "that entry out of the way. Regenerating without emptying leaves one environment's "
                "figures sitting next to another's, which reads as one set of results."
            )
    for entry in entries:
        entry.unlink()


def unit_label(value, unit):
    symbol, decimals = unit
    separator = "" if symbol == "%" else " "
    rounded = round(value, decimals)
    if rounded == 0 and value > 0:
        return f"<{10**-decimals:.{decimals}f}{separator}{symbol}"
    return f"{rounded or 0.0:,.{decimals}f}{separator}{symbol}"


for font in FONTS.glob("*.ttf"):
    font_manager.fontManager.addfont(str(font))
matplotlib.rcParams.update(
    {
        "axes.titlepad": 22,
        "axes.titlelocation": "left",
        "axes.titleweight": 600,
        "axes.titlesize": 13,
        "axes.prop_cycle": matplotlib.cycler(color=list(SERIES_COLOURS)),
        "axes.labelsize": 9,
        "font.sans-serif": [
            font_manager.FontProperties(fname=FONTS / "Outfit-400.ttf").get_name(),
            "Helvetica Neue",
            "Arial",
            "DejaVu Sans",
        ],
        "font.monospace": [
            font_manager.FontProperties(fname=FONTS / "JetBrainsMono-400.ttf").get_name(),
            "Menlo",
            "DejaVu Sans Mono",
        ],
        "font.size": 9,
        "text.color": INK,
        "axes.labelcolor": MUTED,
        "axes.edgecolor": RULE,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
    }
)


def series_colour(position):
    return SERIES_COLOURS[position % len(SERIES_COLOURS)]


def blank_axes(height_inches=4.1):
    figure, axes = pyplot.subplots(figsize=(8.0, height_inches), dpi=200)
    for side in ("top", "right", "left"):
        axes.spines[side].set_visible(False)
    axes.tick_params(labelsize=9, top=False, right=False, length=0)
    axes.set_axisbelow(True)
    return figure, axes


def save(figure, destination):
    figure.tight_layout()
    figure.savefig(destination, facecolor=figure.get_facecolor())
    pyplot.close(figure)
    return destination


def caption(figure, text):
    figure.supxlabel(textwrap.fill(text, width=108), fontsize=8.5, color=MUTED, y=0.015)


def annotate_the_value_axis(axis, unit):
    axis.set_major_formatter(FuncFormatter(lambda value, _: unit_label(value, unit)))
    if unit[1] == 0:
        axis.set_major_locator(MaxNLocator(integer=True, min_n_ticks=1))


def rows_by_largest_value(labelled_values):
    largest = {}
    for label, value in labelled_values:
        largest[label] = max(largest.get(label, 0.0), value)
    return sorted(largest, key=lambda label: largest[label], reverse=True)


def grouped_bars(axes, rows, groups, unit):
    bar_height = 0.8 / len(groups)
    for position, values in enumerate(groups):
        centred = (position - (len(groups) - 1) / 2) * bar_height
        offsets = [index + centred for index in range(len(rows))]
        axes.barh(offsets, values, height=bar_height, color=series_colour(position), linewidth=0)
        gap = max((abs(value) for value in values), default=0.0) * 0.012
        for offset, value in zip(offsets, values, strict=True):
            if value != 0:
                axes.text(
                    value + gap,
                    offset,
                    unit_label(value, unit),
                    va="center",
                    ha="left",
                    fontsize=8.5,
                    color=MUTED,
                    fontfamily="monospace",
                )

    axes.set_yticks(range(len(rows)))
    axes.set_yticklabels(rows, fontsize=9)
    axes.invert_yaxis()
    axes.spines["bottom"].set_visible(False)
    axes.set_xticks([])
    axes.set_xlabel("")
    left, right = axes.get_xlim()
    axes.set_xlim(left, right * 1.18)


NOT_ATTRIBUTED_TO_A_PROGRAM = "kernel, cache and tmpfs"


def write_figures(analysis, destination_directory):
    emptied_for_figures(destination_directory)
    drawings = [
        (f"timeline-repetition-{window.repetition}", partial(delivery_timeline, window))
        for window in analysis.windows
    ]
    drawings.append(("delivery-per-phase", partial(delivery_ratio_per_phase, analysis)))
    if analysis.node_costs:
        drawings += [
            ("cpu-per-node", partial(cpu_per_node, analysis.node_costs)),
            ("memory-per-node", partial(memory_per_node, analysis.node_costs)),
        ]
    if analysis.memory_breakdowns:
        drawings.append(("memory-per-program", partial(memory_per_program, analysis.memory_breakdowns)))
    sampled = {
        name: any(getattr(timeline, name).values for timeline in analysis.resource_timelines)
        for name in ("cpu", "storage")
    }
    if sampled["storage"]:
        drawings.append(("storage-over-time", partial(storage_over_time, analysis)))
    if sampled["cpu"]:
        drawings += [
            ("cpu-over-time", partial(cpu_over_time, analysis)),
            ("memory-over-time", partial(memory_over_time, analysis)),
        ]
    if analysis.interface_costs:
        drawings.append(("traffic-per-interface", partial(traffic_per_interface, analysis.interface_costs)))

    written = [
        save(draw(), destination_directory / f"{analysis.run_id}-{suffix}.png") for suffix, draw in drawings
    ]
    readme = destination_directory / "README.md"
    readme.write_text(as_markdown(analysis))
    return [*written, readme]


def delivery_timeline(window):
    figure, axes = blank_axes()
    axes.axvspan(0, window.injected, color=PARTITION, alpha=0.12, linewidth=0)
    axes.bar(
        [offset for offset, _ in window.per_second],
        [count for _, count in window.per_second],
        width=0.85,
        color=PRIMARY,
        linewidth=0,
    )
    annotate_the_value_axis(axes.xaxis, SECONDS)
    annotate_the_value_axis(axes.yaxis, PACKETS_PER_SECOND)
    axes.set_xlabel("time relative to the start of the impairment")
    axes.set_ylabel("packets arriving at the receiver")
    axes.set_title(
        f"Repetition {window.repetition}: {window.injected:.0f}s link loss on {window.target_node}"
    )
    _legend(
        axes,
        [
            (PRIMARY, 1.0, "packets delivered, matched by sequence number"),
            (PARTITION, 0.12, f"link down: netem loss 100% for {window.injected:.0f}s"),
        ],
    )
    resumed = (
        "delivery never resumed inside the window shown"
        if window.recovery is None
        else f"delivery resumed {window.recovery:.1f}s after the link came back"
    )
    caption(
        figure,
        "A steady UDP flow runs from one edge pod to another through a ClusterIP service that "
        f"EdgeMesh proxies. The shaded span is the {window.injected:.0f}s where all "
        f"traffic on the node's data interface was dropped; {resumed}.",
    )
    return figure


def delivery_ratio_per_phase(analysis):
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
            (label, delivered / sent * 100 if sent else None, colour)
            for label, (sent, delivered), colour in phases
        ],
        PER_CENT,
    )
    annotate_the_value_axis(axes.yaxis, PER_CENT_WHOLE)
    axes.set_xlabel("span of the run, in chronological order")
    axes.set_ylabel("packets delivered\n(share of the packets sent in that span)")
    axes.set_ylim(0, 108)
    axes.set_title("Delivery in every span of the run, in order")
    _legend(axes, [(PRIMARY, 1.0, "link up"), (PARTITION, 1.0, "link down: netem loss 100%")])
    caption(
        figure,
        "One bar per span between impairments, left to right in time. A span reaching 100% means "
        "every packet the sender emitted in it arrived. A link-up span below 100% is time the "
        "service spent recovering, not time the link was down.",
    )
    return figure


def cpu_over_time(analysis):
    return _resource_over_time(
        analysis,
        "cpu",
        PER_CENT_WHOLE,
        (
            "CPU busy\n(share of the node's total CPU time)",
            "CPU on the edge nodes through the run",
            "Busy time from each node's own /proc/stat, differenced between consecutive "
            "samples. This is the whole node: edgecore, the EdgeMesh agent, the CNI "
            "and the traffic generator together.",
        ),
    )


def memory_over_time(analysis):
    return _resource_over_time(
        analysis,
        "memory",
        MEBIBYTES_WHOLE,
        (
            "memory in use\n(total minus available)",
            "Memory on the edge nodes through the run",
            "Total minus available from each node's own /proc/meminfo, one point per "
            "collector sample. The axis is zoomed to the observed range, so a flat line here "
            f"is a few MiB of drift, not a few hundred.{_installed_memory_clause(analysis.node_costs)}",
        ),
    )


def storage_over_time(analysis):
    installed = _largest_total_clause(
        [cost.storage_total for cost in analysis.node_costs], " The filesystem is {:.0f} MiB in total."
    )
    return _resource_over_time(
        analysis,
        "storage",
        MEBIBYTES_WHOLE,
        (
            "storage in use\n(size minus free)",
            "Storage on the edge nodes through the run",
            "statfs on the filesystem holding the metrics spool, which on these nodes is the "
            "same overlay that carries the container images, the edgecore metaManager database "
            f"and the EdgeMesh state. {WHAT_THE_STORAGE_NUMBER_MEANS}{installed}",
        ),
    )


def _resource_over_time(analysis, name, unit, texts):
    axis_label, title, explanation = texts
    is_a_share = unit[0] == "%"
    scale = 100.0 if is_a_share else 1.0 / BYTES_IN_A_MEBIBYTE
    figure, axes = blank_axes()
    entries = []

    for position, timeline in enumerate(analysis.resource_timelines):
        series = getattr(timeline, name)
        if not series.values:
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

    for opens, closes in analysis.impairment_spans:
        axes.axvspan(opens, closes, color=PARTITION, alpha=0.12, linewidth=0)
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


def memory_per_program(breakdowns):
    medians = [
        {
            **{name: median or 0.0 for name, _, median in breakdown.processes},
            NOT_ATTRIBUTED_TO_A_PROGRAM: breakdown.unattributed or 0.0,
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
    explained = (
        "Proportional set size, so a page shared between processes is split between them and the "
        "bars can be added up."
        if {breakdown.metric for breakdown in breakdowns} == {"pss"}
        else "Resident set size, so a page shared between processes is counted in each of them and "
        "the bars add up to more than the node is using."
    )
    caption(
        figure,
        f"Median over the samples of the run, one bar per program name. {explained} The "
        f"'{NOT_ATTRIBUTED_TO_A_PROGRAM}' row is the node's own used memory minus everything the "
        "processes account for, which is kernel memory, page cache and tmpfs.",
    )
    return figure


def _installed_memory_clause(costs):
    return _largest_total_clause(
        [cost.memory_total for cost in costs], " Each node has {:.0f} MiB installed."
    )


def _largest_total_clause(totals, template):
    measured = [total for total in totals if total]
    return template.format(max(measured) / BYTES_IN_A_MEBIBYTE) if measured else ""


def cpu_per_node(costs):
    figure, axes = blank_axes()
    medians = [cost.cpu and cost.cpu.median * 100 for cost in costs]
    peaks = [cost.cpu and cost.cpu.p95 * 100 for cost in costs]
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
        yerr=[[0] * len(whiskered), [max(0.0, peak - median) for _, median, peak in whiskered]],
        fmt="none",
        ecolor=MUTED,
        capsize=4,
        linewidth=1,
    )
    annotate_the_value_axis(axes.yaxis, PER_CENT_WHOLE)
    axes.set_xlabel("edge node")
    axes.set_ylabel("CPU busy\n(share of the node's total CPU time)")
    axes.set_title("CPU on the edge nodes over the whole run")
    _legend(axes, [(PRIMARY, 1.0, "median over the sampling intervals")], whisker_label="95th percentile")
    caption(
        figure,
        "Busy time from the node's own /proc/stat, differenced between consecutive samples. This "
        "is the whole node, so it includes edgecore, the EdgeMesh agent, the CNI and the traffic "
        "generator together.",
    )
    return figure


def memory_per_node(costs):
    figure, axes = blank_axes()
    _labelled_bars(
        axes,
        [(cost.node, cost.memory and cost.memory.median / BYTES_IN_A_MEBIBYTE, PRIMARY) for cost in costs],
        MEBIBYTES_WHOLE,
    )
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


def traffic_per_interface(costs):
    carrying = [
        cost
        for cost in costs
        if cost.sent is None or cost.received is None or max(cost.sent, cost.received) > 0
    ]
    figure, axes = blank_axes()
    labels = [
        f"{cost.node.removeprefix('staging-').removeprefix('exp-')}\n{cost.interface}" for cost in carrying
    ]
    positions = range(len(labels))
    for side, values, colour in (
        (-0.19, [cost.sent for cost in carrying], PRIMARY),
        (0.19, [cost.received for cost in carrying], SECONDARY),
    ):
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
        [(PRIMARY, 1.0, "sent by the node, median"), (SECONDARY, 1.0, "received by the node, median")],
    )
    caption(
        figure,
        "Byte counters from the node's own /proc/net/dev. cni0 carries the pod payload as the "
        "application sent it; eth0 carries the same payload wrapped in the EdgeMesh tunnel plus "
        "the KubeEdge control channel, so the difference between them is the overhead.",
    )
    return figure


def _labelled_bars(axes, bars, unit):
    _bars(axes, [(position, value, colour) for position, (_, value, colour) in enumerate(bars)], unit)
    axes.set_xticks(range(len(bars)))
    axes.set_xticklabels([label for label, _, _ in bars], fontsize=9)
    axes.set_xlim(-0.6, len(bars) - 1 + 0.6)


def _bars(axes, bars, unit, width=0.42, only_the_unmeasured=False):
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


def _legend(axes, entries, whisker_label=None):
    handles = [Patch(facecolor=colour, alpha=opacity, label=label) for colour, opacity, label in entries]
    if whisker_label:
        handles.append(Line2D([0], [0], color=MUTED, linewidth=1, label=whisker_label))
    legend = axes.legend(
        handles=handles,
        frameon=False,
        fontsize=9,
        loc="lower center",
        bbox_to_anchor=(0.5, 1.0),
        ncol=len(handles),
        borderaxespad=0.6,
    )
    for text in legend.get_texts():
        text.set_color(MUTED)
