from __future__ import annotations

import textwrap
from pathlib import Path

FIGURE_WIDTH_INCHES = 8.0
FIGURE_HEIGHT_INCHES = 4.1
DOTS_PER_INCH = 200
TITLE_PAD_POINTS = 26
PUBLICATION_STYLE = ("science", "grid", "no-latex")
CAPTION_CHARACTERS_PER_LINE = 108

INK = "#1a1a1a"
MUTED = "#555b62"
RULE = "#dddddd"
PAPER = "#ffffff"

SERIES_COLOURS = ("#0072b2", "#d55e00", "#009e73")
PRIMARY, SECONDARY, TERTIARY = SERIES_COLOURS
PARTITION = "#cc79a7"


def publication_style():
    import matplotlib
    import scienceplots  # noqa: F401

    matplotlib.use("Agg")
    from matplotlib import pyplot

    pyplot.style.use(PUBLICATION_STYLE)
    matplotlib.rcParams.update(
        {
            "axes.titlepad": TITLE_PAD_POINTS,
            "axes.prop_cycle": matplotlib.cycler(color=list(SERIES_COLOURS)),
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
    axes.spines["top"].set_visible(False)
    axes.spines["right"].set_visible(False)
    for side in ("left", "bottom"):
        axes.spines[side].set_color(RULE)
    axes.tick_params(colors=MUTED, labelsize=9, top=False, right=False)
    axes.yaxis.grid(visible=True, color=RULE, linewidth=0.5, alpha=0.8)
    axes.xaxis.grid(visible=False)
    axes.set_axisbelow(True)
    axes.title.set_color(INK)
    axes.title.set_fontsize(12)
    axes.xaxis.label.set_color(MUTED)
    axes.yaxis.label.set_color(MUTED)
    return figure, axes


def caption(figure, text: str) -> None:
    figure.supxlabel(
        textwrap.fill(text, width=CAPTION_CHARACTERS_PER_LINE),
        fontsize=8.5,
        color=MUTED,
        y=0.015,
    )


def save(figure, destination: Path) -> Path:
    figure.tight_layout()
    figure.savefig(destination, facecolor=figure.get_facecolor())
    figure.clf()
    return destination
