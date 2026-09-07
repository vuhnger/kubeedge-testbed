from __future__ import annotations

import textwrap
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .units import Unit

FIGURE_WIDTH_INCHES = 8.0
FIGURE_HEIGHT_INCHES = 4.1
DOTS_PER_INCH = 200
TITLE_PAD_POINTS = 22
CAPTION_CHARACTERS_PER_LINE = 108

VENDORED_FONT_DIRECTORY = Path(__file__).resolve().parents[2] / "assets" / "fonts"
TEXT_TYPEFACE_FILE = "Outfit-400.ttf"
VALUE_TYPEFACE_FILE = "JetBrainsMono-400.ttf"
FALLBACK_FAMILIES = ["Helvetica Neue", "Arial", "DejaVu Sans"]

INK = "#101418"
MUTED = "#6b7280"
RULE = "#e8eaee"
PAPER = "#ffffff"

SERIES_COLOURS = ("#4f46e5", "#0891b2", "#db2777")
PRIMARY, SECONDARY = SERIES_COLOURS[:2]
PARTITION = "#f59e0b"

LABEL_WEIGHT = 400
TITLE_WEIGHT = 600
VALUE_LABEL_GAP_FRACTION = 0.012
VALUE_LABEL_FONT_SIZE = 8.5
LABEL_FONT_SIZE = 9
TITLE_FONT_SIZE = 13
VALUE_AXIS_HEADROOM = 1.18
GROUPED_BAR_SPAN = 0.8


def register_the_vendored_fonts() -> tuple[str, str]:
    from matplotlib import font_manager

    family_by_file = {}
    for path in sorted(VENDORED_FONT_DIRECTORY.glob("*.ttf")):
        font_manager.fontManager.addfont(str(path))
        family_by_file[path.name] = font_manager.ft2font.FT2Font(str(path)).family_name

    text_family = _required(family_by_file, TEXT_TYPEFACE_FILE)
    value_family = _required(family_by_file, VALUE_TYPEFACE_FILE)
    for family in (text_family, value_family):
        _require_matplotlib_to_resolve(family)
    return text_family, value_family


def _required(family_by_file: dict[str, str], wanted: str) -> str:
    try:
        return family_by_file[wanted]
    except KeyError:
        raise FileNotFoundError(
            f"{wanted} is missing from {VENDORED_FONT_DIRECTORY}. The figures pin their own "
            "typefaces so they render the same here and in CI, and matplotlib falls back to its "
            "own font without saying so, which would silently restyle every figure in the thesis"
        ) from None


def _require_matplotlib_to_resolve(family: str) -> None:
    from matplotlib import font_manager

    try:
        font_manager.findfont(font_manager.FontProperties(family=family), fallback_to_default=False)
    except ValueError:
        raise LookupError(
            f"matplotlib registered a file for '{family}' but cannot resolve the family, so it "
            "would draw every label in its default font instead"
        ) from None


def publication_style():
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import pyplot

    text_family, value_family = register_the_vendored_fonts()
    matplotlib.rcParams.update(
        {
            "axes.titlepad": TITLE_PAD_POINTS,
            "axes.titlelocation": "left",
            "axes.titleweight": TITLE_WEIGHT,
            "axes.titlesize": TITLE_FONT_SIZE,
            "axes.prop_cycle": matplotlib.cycler(color=list(SERIES_COLOURS)),
            "axes.grid": False,
            "axes.labelweight": LABEL_WEIGHT,
            "axes.labelsize": LABEL_FONT_SIZE,
            "font.family": "sans-serif",
            "font.sans-serif": [text_family, *FALLBACK_FAMILIES],
            "font.monospace": [value_family, "Menlo", "DejaVu Sans Mono"],
            "font.weight": LABEL_WEIGHT,
            "font.size": LABEL_FONT_SIZE,
            "legend.frameon": False,
            "legend.fontsize": 8.5,
            "figure.facecolor": PAPER,
            "savefig.facecolor": PAPER,
            "text.color": INK,
            "axes.labelcolor": MUTED,
            "axes.edgecolor": RULE,
            "xtick.color": MUTED,
            "ytick.color": MUTED,
            "xtick.direction": "out",
            "ytick.direction": "out",
            "xtick.minor.visible": False,
            "ytick.minor.visible": False,
        }
    )
    return pyplot


def blank_axes(width_inches: float = FIGURE_WIDTH_INCHES, height_inches: float = FIGURE_HEIGHT_INCHES):
    pyplot = publication_style()

    figure, axes = pyplot.subplots(figsize=(width_inches, height_inches), dpi=DOTS_PER_INCH)
    figure.patch.set_facecolor(PAPER)
    axes.set_facecolor(PAPER)
    for side in ("top", "right", "left"):
        axes.spines[side].set_visible(False)
    axes.spines["bottom"].set_color(RULE)
    axes.tick_params(colors=MUTED, labelsize=9, top=False, right=False, length=0)
    axes.grid(visible=False)
    axes.set_axisbelow(True)
    axes.title.set_color(INK)
    axes.title.set_fontsize(TITLE_FONT_SIZE)
    axes.xaxis.label.set_color(MUTED)
    axes.yaxis.label.set_color(MUTED)
    return figure, axes


@dataclass(frozen=True)
class BarGroup:
    label: str
    values: Sequence[float]


def rows_by_largest_value(labelled_values: Iterable[tuple[str, float]]) -> list[str]:
    largest: dict[str, float] = {}
    for label, value in labelled_values:
        largest[label] = max(largest.get(label, 0.0), value)
    return sorted(largest, key=lambda label: largest[label], reverse=True)


def series_colour(position: int) -> str:
    return SERIES_COLOURS[position % len(SERIES_COLOURS)]


def grouped_bars(axes, rows: Sequence[str], groups: Sequence[BarGroup], unit: Unit) -> None:
    bar_height = GROUPED_BAR_SPAN / len(groups)
    for position, group in enumerate(groups):
        centred = (position - (len(groups) - 1) / 2) * bar_height
        offsets = [index + centred for index in range(len(rows))]
        axes.barh(offsets, group.values, height=bar_height, color=series_colour(position), linewidth=0)
        label_bar_ends(axes, offsets, group.values, unit)

    axes.set_yticks(range(len(rows)))
    axes.set_yticklabels(rows, fontsize=9)
    axes.invert_yaxis()
    hide_the_value_axis(axes)


def label_bar_ends(axes, positions, values, unit: Unit) -> None:
    reach = max((abs(value) for value in values), default=0.0)
    if reach == 0:
        return
    gap = reach * VALUE_LABEL_GAP_FRACTION

    for position, value in zip(positions, values, strict=True):
        if value == 0:
            continue
        axes.text(
            value + gap,
            position,
            unit.label(value),
            va="center",
            ha="left",
            fontsize=VALUE_LABEL_FONT_SIZE,
            color=MUTED,
            fontfamily="monospace",
        )


def annotate_the_value_axis(axis, unit: Unit) -> None:
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    axis.set_major_formatter(FuncFormatter(lambda value, _: unit.label(value)))
    if unit.counts_whole_things:
        axis.set_major_locator(MaxNLocator(integer=True, min_n_ticks=1))


def hide_the_value_axis(axes) -> None:
    axes.spines["bottom"].set_visible(False)
    axes.set_xticks([])
    axes.set_xlabel("")
    left, right = axes.get_xlim()
    axes.set_xlim(left, right * VALUE_AXIS_HEADROOM)


def caption(figure, text: str) -> None:
    figure.supxlabel(
        textwrap.fill(text, width=CAPTION_CHARACTERS_PER_LINE),
        fontsize=8.5,
        color=MUTED,
        y=0.015,
    )


def save(figure, destination: Path) -> Path:
    from matplotlib import pyplot

    figure.tight_layout()
    figure.savefig(destination, facecolor=figure.get_facecolor())
    pyplot.close(figure)
    return destination
