from __future__ import annotations

import textwrap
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
    TITLE_FONT_SIZE,
    muted_legend,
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


def _centre(box: Box) -> tuple[float, float]:
    return (box.column + BOX_WIDTH / 2, box.row + BOX_HEIGHT / 2)


def write_diagram_png(diagram: Diagram, destination: Path) -> Path:
    pyplot = publication_style()
    figure, axes = pyplot.subplots(
        figsize=(
            (diagram.columns - 1 + BOX_WIDTH + 2 * SIDE_MARGIN) * COLUMN_PITCH_INCHES,
            (diagram.rows - 1 + BOX_HEIGHT + SPACE_ABOVE_FOR_THE_HEADING + SPACE_BELOW_FOR_THE_LEGEND)
            * ROW_PITCH_INCHES,
        ),
        dpi=DOTS_PER_INCH,
    )
    _prepare_canvas(axes, diagram)

    boxes = {box.identifier: box for box in diagram.boxes}
    for connection in diagram.connections:
        _draw_connection(axes, connection, boxes[connection.origin], boxes[connection.target])
    for box in diagram.boxes:
        _draw_box(axes, box)

    _draw_heading(axes, diagram)
    _draw_relation_legend(axes, diagram)
    figure.patch.set_facecolor(PAPER)
    return save(figure, destination)


def _prepare_canvas(axes, diagram: Diagram) -> None:
    axes.set_xlim(-SIDE_MARGIN, diagram.columns - 1 + BOX_WIDTH + SIDE_MARGIN)
    axes.set_ylim(
        -SPACE_ABOVE_FOR_THE_HEADING,
        diagram.rows - 1 + BOX_HEIGHT + SPACE_BELOW_FOR_THE_LEGEND,
    )
    axes.set_facecolor(PAPER)
    axes.set_axis_off()
    axes.invert_yaxis()


def _draw_box(axes, box: Box) -> None:
    from matplotlib.patches import FancyBboxPatch

    axes.add_patch(
        FancyBboxPatch(
            (box.column, box.row),
            BOX_WIDTH,
            BOX_HEIGHT,
            boxstyle="round,pad=0,rounding_size=0.05",
            facecolor=FILL_BY_ACCENT[box.accent],
            edgecolor=STROKE_BY_ACCENT[box.accent],
            linewidth=1.2,
            zorder=3,
        )
    )

    centre_x, centre_y = _centre(box)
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


def _draw_connection(axes, connection: Connection, origin: Box, target: Box) -> None:
    from matplotlib.patches import FancyArrowPatch

    start = _border_point(origin, _centre(target))
    end = _border_point(target, _centre(origin))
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
    sideways = abs(end[0] - start[0]) > abs(end[1] - start[1])
    middle_x = (start[0] + end[0]) / 2
    middle_y = (start[1] + end[1]) / 2
    axes.text(
        middle_x,
        middle_y + LABEL_OFFSET_BELOW_A_SIDEWAYS_ARROW if sideways else middle_y,
        textwrap.fill(
            connection.label.replace("\n", " "),
            width=SIDEWAYS_LABEL_CHARACTERS_PER_LINE if sideways else CONNECTION_LABEL_CHARACTERS_PER_LINE,
        ),
        fontsize=CONNECTION_LABEL_FONT_SIZE,
        color=colour,
        ha="center",
        va="center",
        zorder=5,
        bbox={"facecolor": PAPER, "edgecolor": "none", "pad": 1.6},
    )


def _border_point(box: Box, towards: tuple[float, float]) -> tuple[float, float]:
    centre_x, centre_y = _centre(box)
    horizontal = towards[0] - centre_x
    vertical = towards[1] - centre_y
    if horizontal == 0 and vertical == 0:
        return (centre_x, centre_y)

    scale = min(
        BOX_WIDTH / 2 / abs(horizontal) if horizontal else float("inf"),
        BOX_HEIGHT / 2 / abs(vertical) if vertical else float("inf"),
    )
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
    muted_legend(axes, handles, fontsize=8, loc="lower left", bbox_to_anchor=(0.0, 0.0), ncol=len(handles))
