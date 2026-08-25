from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .formatting import BYTES_IN_A_MEBIBYTE
from .metrics import InterfaceCost, NodeCost, RunAnalysis, WindowOutcome
from .statistics import Distribution

FIGURE_WIDTH_INCHES = 8.0
FIGURE_HEIGHT_INCHES = 3.7
DOTS_PER_INCH = 200
BAR_HALF_WIDTH = 0.19
TITLE_PAD_POINTS = 26

INK = "#16232b"
MUTED = "#5c6b74"
RULE = "#d3dade"
DELIVERED = "#1d6f8b"
PARTITION = "#b3402f"
PAPER = "#ffffff"


@dataclass(frozen=True)
class Bars:
    labels: Sequence[str]
    values: Sequence[float]
    colours: Sequence[str]


def write_figures(analysis: RunAnalysis, destination_directory: Path) -> list[Path]:
    destination_directory.mkdir(parents=True, exist_ok=True)
    written: list[Path] = [
        _save(
            delivery_timeline(window),
            destination_directory / f"{analysis.run_id}-timeline-repetition-{window.repetition}.png",
        )
        for window in analysis.windows
    ]

    written.append(
        _save(
            delivery_ratio_per_phase(analysis),
            destination_directory / f"{analysis.run_id}-delivery-per-phase.png",
        )
    )

    if analysis.node_costs:
        written.append(
            _save(
                cpu_per_node(analysis.node_costs),
                destination_directory / f"{analysis.run_id}-cpu-per-node.png",
            )
        )
        written.append(
            _save(
                memory_per_node(analysis.node_costs),
                destination_directory / f"{analysis.run_id}-memory-per-node.png",
            )
        )

    if analysis.interface_costs:
        written.append(
            _save(
                traffic_per_interface(analysis.interface_costs),
                destination_directory / f"{analysis.run_id}-traffic-per-interface.png",
            )
        )

    return written


def delivery_timeline(window: WindowOutcome):
    figure, axes = _blank_axes()
    offsets = [offset for offset, _ in window.delivered_per_second]
    delivered = [count for _, count in window.delivered_per_second]

    axes.axvspan(0, window.injected_seconds, color=PARTITION, alpha=0.12, linewidth=0)
    axes.bar(offsets, delivered, width=0.85, color=DELIVERED, linewidth=0)
    axes.set_xlabel("time relative to the start of the impairment (seconds)")
    axes.set_ylabel("packets arriving at the receiver\n(packets per second)")
    axes.set_title(
        f"Repetition {window.repetition}: {window.injected_seconds:.0f}s link loss on {window.target_node}"
    )
    _legend(
        axes,
        [
            (DELIVERED, 1.0, "packets delivered, matched by sequence number"),
            (PARTITION, 0.12, f"link down: netem loss 100% for {window.injected_seconds:.0f}s"),
        ],
    )
    return figure


def delivery_ratio_per_phase(analysis: RunAnalysis):
    labels: list[str] = []
    values: list[float] = []
    colours: list[str] = []

    def add(label: str, delivery, colour: str) -> None:
        ratio = delivery.delivery_ratio
        if ratio is None:
            return
        labels.append(label)
        values.append(ratio * 100)
        colours.append(colour)

    for position, window in enumerate(analysis.windows):
        if position == 0:
            add("baseline", window.before, DELIVERED)
        add(f"link down\n{window.repetition}", window.during, PARTITION)
        add(_span_after(window, position, len(analysis.windows)), window.after, DELIVERED)

    figure, axes = _blank_axes()
    _labelled_bars(axes, Bars(labels, values, colours), "{:.1f}")
    axes.set_xlabel("span of the run, in chronological order")
    axes.set_ylabel("packets delivered\n(per cent of packets sent in that span)")
    axes.set_ylim(0, 108)
    axes.set_title("Delivery in every span of the run, in order")
    _legend(
        axes,
        [
            (DELIVERED, 1.0, "link up"),
            (PARTITION, 1.0, "link down: netem loss 100%"),
        ],
    )
    return figure


def _span_after(window: WindowOutcome, position: int, total: int) -> str:
    if position + 1 == total:
        return "tail"
    return f"between\n{window.repetition}-{window.repetition + 1}"


def cpu_per_node(costs: Sequence[NodeCost]):
    figure, axes = _blank_axes()
    labels = [cost.node for cost in costs]
    medians = [_median_or_zero(cost.cpu_busy_fraction) * 100 for cost in costs]
    peaks = [_percentile_or_zero(cost.cpu_busy_fraction) * 100 for cost in costs]

    _labelled_bars(
        axes,
        Bars(labels, medians, [DELIVERED] * len(labels)),
        "{:.2f}",
        label_offset=(-34, 2),
    )
    axes.errorbar(
        range(len(labels)),
        medians,
        yerr=[[0] * len(labels), _reach_above(medians, peaks)],
        fmt="none",
        ecolor=MUTED,
        capsize=4,
        linewidth=1,
    )
    axes.set_xlabel("edge node")
    axes.set_ylabel("CPU busy\n(per cent of the node's total CPU time)")
    axes.set_title("CPU on the edge nodes over the whole run")
    _legend(
        axes,
        [(DELIVERED, 1.0, "median over the sampling intervals")],
        whisker_label="95th percentile",
    )
    return figure


def memory_per_node(costs: Sequence[NodeCost]):
    figure, axes = _blank_axes()
    labels = [cost.node for cost in costs]
    values = [_median_or_zero(cost.memory_used_bytes) / BYTES_IN_A_MEBIBYTE for cost in costs]

    _labelled_bars(axes, Bars(labels, values, [DELIVERED] * len(labels)), "{:.0f}")
    axes.set_xlabel("edge node")
    axes.set_ylabel("memory in use\n(MiB, total minus available)")
    axes.set_title("Memory on the edge nodes over the whole run")
    _legend(axes, [(DELIVERED, 1.0, "median over the sampling intervals")])
    return figure


def traffic_per_interface(costs: Sequence[InterfaceCost]):
    carrying = [cost for cost in costs if _carried_anything(cost)]
    figure, axes = _blank_axes()
    labels = [f"{_short(cost.node)}\n{cost.interface}" for cost in carrying]
    sent = [_median_or_zero(cost.sent_bytes_per_second) for cost in carrying]
    received = [_median_or_zero(cost.received_bytes_per_second) for cost in carrying]

    positions = range(len(labels))
    axes.bar(
        [position - BAR_HALF_WIDTH for position in positions],
        sent,
        width=BAR_HALF_WIDTH * 2,
        color=DELIVERED,
        linewidth=0,
    )
    axes.bar(
        [position + BAR_HALF_WIDTH for position in positions],
        received,
        width=BAR_HALF_WIDTH * 2,
        color=PARTITION,
        linewidth=0,
    )
    axes.set_xticks(list(positions))
    axes.set_xticklabels(labels, fontsize=9)
    axes.set_xlabel("node and network interface")
    axes.set_ylabel("throughput\n(bytes per second)")
    axes.set_title("Traffic on every interface that carried anything")
    _legend(
        axes,
        [
            (DELIVERED, 1.0, "sent by the node, median"),
            (PARTITION, 1.0, "received by the node, median"),
        ],
    )
    return figure


def _carried_anything(cost: InterfaceCost) -> bool:
    sent = _median_or_zero(cost.sent_bytes_per_second)
    return max(sent, _median_or_zero(cost.received_bytes_per_second)) > 0


def _labelled_bars(
    axes,
    bars: Bars,
    number_format: str,
    label_offset: tuple[int, int] = (0, 3),
) -> None:
    positions = range(len(bars.labels))
    axes.bar(positions, bars.values, width=0.62, color=list(bars.colours), linewidth=0)
    axes.set_xticks(list(positions))
    axes.set_xticklabels(bars.labels, fontsize=9)
    for position, value in zip(positions, bars.values, strict=True):
        axes.annotate(
            number_format.format(value),
            xy=(position, value),
            xytext=label_offset,
            textcoords="offset points",
            ha="center",
            fontsize=9,
            color=INK,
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


def _blank_axes():
    import matplotlib

    matplotlib.use("Agg")
    matplotlib.rcParams["axes.titlepad"] = TITLE_PAD_POINTS
    from matplotlib import pyplot

    figure, axes = pyplot.subplots(figsize=(FIGURE_WIDTH_INCHES, FIGURE_HEIGHT_INCHES), dpi=DOTS_PER_INCH)
    figure.patch.set_facecolor(PAPER)
    axes.set_facecolor(PAPER)
    axes.spines["top"].set_visible(False)
    axes.spines["right"].set_visible(False)
    for side in ("left", "bottom"):
        axes.spines[side].set_color(RULE)
    axes.tick_params(colors=MUTED, labelsize=9)
    axes.yaxis.grid(visible=True, color=RULE, linewidth=0.6, alpha=0.7)
    axes.set_axisbelow(True)
    axes.title.set_color(INK)
    axes.title.set_fontsize(11)
    axes.xaxis.label.set_color(MUTED)
    axes.yaxis.label.set_color(MUTED)
    return figure, axes


def _save(figure, destination: Path) -> Path:
    figure.tight_layout()
    figure.savefig(destination, facecolor=figure.get_facecolor())
    figure.clf()
    return destination


def _reach_above(medians: Sequence[float], peaks: Sequence[float]) -> list[float]:
    return [max(0.0, peak - median) for peak, median in zip(peaks, medians, strict=True)]


def _median_or_zero(distribution: Distribution | None) -> float:
    return 0.0 if distribution is None else distribution.median


def _percentile_or_zero(distribution: Distribution | None) -> float:
    return 0.0 if distribution is None else distribution.ninety_fifth_percentile


def _short(node: str) -> str:
    return node.removeprefix("staging-").removeprefix("exp-")
