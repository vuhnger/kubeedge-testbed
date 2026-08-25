from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path

from testbed.diagram import Accent, Box, Connection, Diagram, Relation

from .style import (
    DOTS_PER_INCH,
    INK,
    MUTED,
    PAPER,
    PARTITION,
    PRIMARY,
    SECONDARY,
    publication_style,
    save,
)

COLUMN_PITCH_INCHES = 3.1
ROW_PITCH_INCHES = 1.6
BOX_WIDTH = 0.84
BOX_HEIGHT = 0.62
SIDE_MARGIN = 0.16
SPACE_ABOVE_FOR_THE_HEADING = 0.66
SPACE_BELOW_FOR_THE_LEGEND = 0.42

TITLE_FONT_SIZE = 13
SUBTITLE_FONT_SIZE = 9
BOX_TITLE_FONT_SIZE = 9.5
BOX_DETAIL_FONT_SIZE = 8
CONNECTION_LABEL_FONT_SIZE = 7.5
BOX_TITLE_CHARACTERS_PER_LINE = 34
BOX_DETAIL_CHARACTERS_PER_LINE = 40
SUBTITLE_CHARACTERS_PER_LINE = 118
CONNECTION_LABEL_CHARACTERS_PER_LINE = 26
LABEL_OFFSET_BELOW_A_SIDEWAYS_ARROW = 0.42
SIDEWAYS_LABEL_CHARACTERS_PER_LINE = 24

FILL_BY_ACCENT = {
    Accent.CLOUD: "#e7f0ee",
    Accent.EDGE: "#fbeee5",
    Accent.STAGING: "#e9eff6",
    Accent.EXPERIMENT: "#e7f0ee",
    Accent.SHARED: "#f1efeb",
}

STROKE_BY_ACCENT = {
    Accent.CLOUD: PRIMARY,
    Accent.EDGE: PARTITION,
    Accent.STAGING: SECONDARY,
    Accent.EXPERIMENT: PRIMARY,
    Accent.SHARED: MUTED,
}

STROKE_BY_RELATION = {
    Relation.CONTROL_CHANNEL: SECONDARY,
    Relation.SERVICE_TUNNEL: PRIMARY,
    Relation.DEPLOYMENT: MUTED,
    Relation.PROMOTION: PARTITION,
}

RELATION_LEGEND = {
    Relation.CONTROL_CHANNEL: "control channel to CloudCore",
    Relation.SERVICE_TUNNEL: "EdgeMesh service tunnel",
    Relation.DEPLOYMENT: "deployed by Flux, then measured",
    Relation.PROMOTION: "promotion between environments",
}


@dataclass(frozen=True)
class Rectangle:
    left: float
    bottom: float
    width: float
    height: float

    @property
    def centre(self) -> tuple[float, float]:
        return (self.left + self.width / 2, self.bottom + self.height / 2)


def write_diagram_png(diagram: Diagram, destination: Path) -> Path:
    pyplot = publication_style()
    figure, axes = pyplot.subplots(
        figsize=_figure_size(diagram),
        dpi=DOTS_PER_INCH,
    )
    _prepare_canvas(axes, diagram)

    rectangles = {box.identifier: _rectangle_for(box) for box in diagram.boxes}
    for connection in diagram.connections:
        _draw_connection(axes, connection, rectangles[connection.origin], rectangles[connection.target])
    for box in diagram.boxes:
        _draw_box(axes, box, rectangles[box.identifier])

    _draw_heading(axes, diagram)
    _draw_relation_legend(axes, diagram)
    figure.patch.set_facecolor(PAPER)
    return save(figure, destination)


def _figure_size(diagram: Diagram) -> tuple[float, float]:
    width = (_canvas_width(diagram)) * COLUMN_PITCH_INCHES
    height = (_canvas_height(diagram)) * ROW_PITCH_INCHES
    return (width, height)


def _canvas_width(diagram: Diagram) -> float:
    return diagram.columns - 1 + BOX_WIDTH + 2 * SIDE_MARGIN


def _canvas_height(diagram: Diagram) -> float:
    return diagram.rows - 1 + BOX_HEIGHT + SPACE_ABOVE_FOR_THE_HEADING + SPACE_BELOW_FOR_THE_LEGEND


def _prepare_canvas(axes, diagram: Diagram) -> None:
    axes.set_xlim(-SIDE_MARGIN, diagram.columns - 1 + BOX_WIDTH + SIDE_MARGIN)
    axes.set_ylim(
        -SPACE_ABOVE_FOR_THE_HEADING,
        diagram.rows - 1 + BOX_HEIGHT + SPACE_BELOW_FOR_THE_LEGEND,
    )
    axes.set_facecolor(PAPER)
    axes.set_axis_off()
    axes.invert_yaxis()


def _rectangle_for(box: Box) -> Rectangle:
    return Rectangle(left=box.column, bottom=box.row, width=BOX_WIDTH, height=BOX_HEIGHT)


def _draw_box(axes, box: Box, rectangle: Rectangle) -> None:
    from matplotlib.patches import FancyBboxPatch

    axes.add_patch(
        FancyBboxPatch(
            (rectangle.left, rectangle.bottom),
            rectangle.width,
            rectangle.height,
            boxstyle="round,pad=0,rounding_size=0.05",
            facecolor=FILL_BY_ACCENT[box.accent],
            edgecolor=STROKE_BY_ACCENT[box.accent],
            linewidth=1.2,
            zorder=3,
        )
    )

    centre_x, centre_y = rectangle.centre
    title = textwrap.fill(box.title, width=BOX_TITLE_CHARACTERS_PER_LINE)
    detail = "\n".join(
        textwrap.fill(line, width=BOX_DETAIL_CHARACTERS_PER_LINE) for line in box.detail.split("\n")
    )
    axes.text(
        centre_x,
        centre_y - 0.09,
        title,
        fontsize=BOX_TITLE_FONT_SIZE,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )
    axes.text(
        centre_x,
        centre_y + 0.11,
        detail,
        fontsize=BOX_DETAIL_FONT_SIZE,
        color=MUTED,
        ha="center",
        va="center",
        zorder=4,
    )


def _draw_connection(axes, connection: Connection, origin: Rectangle, target: Rectangle) -> None:
    from matplotlib.patches import FancyArrowPatch

    start = _border_point(origin, target.centre)
    end = _border_point(target, origin.centre)
    colour = STROKE_BY_RELATION[connection.relation]

    axes.add_patch(
        FancyArrowPatch(
            start,
            end,
            arrowstyle="-|>",
            mutation_scale=11,
            linewidth=1.2,
            color=colour,
            shrinkA=0,
            shrinkB=0,
            zorder=2,
        )
    )
    label_x, label_y = _label_position(start, end)
    axes.text(
        label_x,
        label_y,
        textwrap.fill(
            connection.label.replace("\n", " "),
            width=_label_width(start, end),
        ),
        fontsize=CONNECTION_LABEL_FONT_SIZE,
        color=colour,
        ha="center",
        va="center",
        zorder=5,
        bbox={"facecolor": PAPER, "edgecolor": "none", "pad": 1.6},
    )


def _label_width(start: tuple[float, float], end: tuple[float, float]) -> int:
    if _runs_sideways(start, end):
        return SIDEWAYS_LABEL_CHARACTERS_PER_LINE
    return CONNECTION_LABEL_CHARACTERS_PER_LINE


def _label_position(start: tuple[float, float], end: tuple[float, float]) -> tuple[float, float]:
    middle = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
    if not _runs_sideways(start, end):
        return middle
    return (middle[0], middle[1] + LABEL_OFFSET_BELOW_A_SIDEWAYS_ARROW)


def _runs_sideways(start: tuple[float, float], end: tuple[float, float]) -> bool:
    return abs(end[0] - start[0]) > abs(end[1] - start[1])


def _border_point(rectangle: Rectangle, towards: tuple[float, float]) -> tuple[float, float]:
    centre_x, centre_y = rectangle.centre
    horizontal = towards[0] - centre_x
    vertical = towards[1] - centre_y
    if horizontal == 0 and vertical == 0:
        return (centre_x, centre_y)

    half_width = rectangle.width / 2
    half_height = rectangle.height / 2
    scales = [
        half_width / abs(horizontal) if horizontal else float("inf"),
        half_height / abs(vertical) if vertical else float("inf"),
    ]
    scale = min(scales)
    return (centre_x + horizontal * scale, centre_y + vertical * scale)


def _draw_heading(axes, diagram: Diagram) -> None:
    left = -SIDE_MARGIN
    top = -SPACE_ABOVE_FOR_THE_HEADING
    axes.text(
        left,
        top + 0.10,
        diagram.title,
        fontsize=TITLE_FONT_SIZE,
        fontweight="bold",
        color=INK,
        ha="left",
        va="top",
    )
    axes.text(
        left,
        top + 0.36,
        textwrap.fill(diagram.subtitle, width=SUBTITLE_CHARACTERS_PER_LINE),
        fontsize=SUBTITLE_FONT_SIZE,
        color=MUTED,
        ha="left",
        va="top",
    )


def _draw_relation_legend(axes, diagram: Diagram) -> None:
    from matplotlib.lines import Line2D

    relations = sorted({connection.relation for connection in diagram.connections})
    if not relations:
        return
    handles = [
        Line2D(
            [],
            [],
            color=STROKE_BY_RELATION[relation],
            linewidth=1.6,
            label=RELATION_LEGEND[relation],
        )
        for relation in relations
    ]
    legend = axes.legend(
        handles=handles,
        loc="lower left",
        bbox_to_anchor=(0.0, 0.0),
        ncol=len(handles),
        frameon=False,
        fontsize=8,
    )
    for text in legend.get_texts():
        text.set_color(MUTED)
