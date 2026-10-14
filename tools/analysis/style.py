from __future__ import annotations

import textwrap
from collections.abc import Iterable, Sequence
from pathlib import Path

from .units import unit_label

FIGURE_WIDTH_INCHES = 8.0
FIGURE_HEIGHT_INCHES = 4.1
DOTS_PER_INCH = 200

VENDORED_FONT_DIRECTORY = Path(__file__).resolve().parents[2] / "assets" / "fonts"
TEXT_TYPEFACE_FILE = "Outfit-400.ttf"
VALUE_TYPEFACE_FILE = "JetBrainsMono-400.ttf"

INK = "#101418"
MUTED = "#6b7280"
RULE = "#e8eaee"
PAPER = "#ffffff"

SERIES_COLOURS = ("#4f46e5", "#0891b2", "#db2777")
PRIMARY, SECONDARY = SERIES_COLOURS[:2]
PARTITION = "#f59e0b"

LABEL_FONT_SIZE = 9
TITLE_FONT_SIZE = 13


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
            "axes.titlepad": 22,
            "axes.titlelocation": "left",
            "axes.titleweight": 600,
            "axes.titlesize": TITLE_FONT_SIZE,
            "axes.prop_cycle": matplotlib.cycler(color=list(SERIES_COLOURS)),
            "axes.labelsize": LABEL_FONT_SIZE,
            "font.sans-serif": [text_family, "Helvetica Neue", "Arial", "DejaVu Sans"],
            "font.monospace": [value_family, "Menlo", "DejaVu Sans Mono"],
            "font.size": LABEL_FONT_SIZE,
            "text.color": INK,
            "axes.labelcolor": MUTED,
            "axes.edgecolor": RULE,
            "xtick.color": MUTED,
            "ytick.color": MUTED,
        }
    )
    return pyplot


def blank_axes(width_inches: float = FIGURE_WIDTH_INCHES, height_inches: float = FIGURE_HEIGHT_INCHES):
    pyplot = publication_style()

    figure, axes = pyplot.subplots(figsize=(width_inches, height_inches), dpi=DOTS_PER_INCH)
    for side in ("top", "right", "left"):
        axes.spines[side].set_visible(False)
    axes.tick_params(labelsize=9, top=False, right=False, length=0)
    axes.set_axisbelow(True)
    return figure, axes


def rows_by_largest_value(labelled_values: Iterable[tuple[str, float]]) -> list[str]:
    largest: dict[str, float] = {}
    for label, value in labelled_values:
        largest[label] = max(largest.get(label, 0.0), value)
    return sorted(largest, key=lambda label: largest[label], reverse=True)


def series_colour(position: int) -> str:
    return SERIES_COLOURS[position % len(SERIES_COLOURS)]


def grouped_bars(axes, rows: Sequence[str], groups: Sequence[Sequence[float]], unit) -> None:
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


def annotate_the_value_axis(axis, unit) -> None:
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    axis.set_major_formatter(FuncFormatter(lambda value, _: unit_label(value, unit)))
    if unit[1] == 0:
        axis.set_major_locator(MaxNLocator(integer=True, min_n_ticks=1))


def caption(figure, text: str) -> None:
    figure.supxlabel(
        textwrap.fill(text, width=108),
        fontsize=8.5,
        color=MUTED,
        y=0.015,
    )


def muted_legend(axes, handles: Sequence[object], fontsize: float, **placement) -> None:
    legend = axes.legend(handles=handles, frameon=False, fontsize=fontsize, **placement)
    for text in legend.get_texts():
        text.set_color(MUTED)


def save(figure, destination: Path) -> Path:
    from matplotlib import pyplot

    figure.tight_layout()
    figure.savefig(destination, facecolor=figure.get_facecolor())
    pyplot.close(figure)
    return destination
