from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .diagram import Accent, Box, Connection, Diagram, Relation

SCENE_TYPE = "excalidraw"
SCENE_VERSION = 2
SCENE_SOURCE = "https://github.com/vuhnger/kubeedge-testbed"

BOX_WIDTH = 300
BOX_HEIGHT = 128
COLUMN_PITCH = 380
ROW_PITCH = 300
TITLE_FONT_SIZE = 20
SUBTITLE_FONT_SIZE = 13
LABEL_FONT_SIZE = 15
CONNECTION_LABEL_FONT_SIZE = 12
CONNECTION_LABEL_WIDTH = 200
LINE_HEIGHT = 1.25

INK = "#1d2733"
MUTED = "#6d7885"

FILL_BY_ACCENT = {
    Accent.CLOUD: "#e7f0ee",
    Accent.EDGE: "#fdf1e9",
    Accent.STAGING: "#e9eff6",
    Accent.EXPERIMENT: "#e7f0ee",
    Accent.SHARED: "#f2f0ec",
}


@dataclass(frozen=True)
class TextLayout:
    x: float
    y: float
    width: float
    font_size: int
    align: str
    colour: str


STROKE_BY_RELATION = {
    Relation.CONTROL_CHANNEL: "#3f6f9f",
    Relation.SERVICE_TUNNEL: "#1b6b5f",
    Relation.DEPLOYMENT: "#6d7885",
    Relation.PROMOTION: "#d4703f",
}


def as_excalidraw_scene(diagram: Diagram) -> str:
    elements: list[dict[str, Any]] = []
    _add_heading(elements, diagram)
    box_element_by_identifier = {
        box.identifier: _add_box(elements, box, f"box-{position + 1}")
        for position, box in enumerate(diagram.boxes)
    }
    for position, connection in enumerate(diagram.connections):
        _add_connection(
            elements,
            connection,
            box_element_by_identifier[connection.origin],
            box_element_by_identifier[connection.target],
            f"connection-{position + 1}",
        )

    document = {
        "type": SCENE_TYPE,
        "version": SCENE_VERSION,
        "source": SCENE_SOURCE,
        "elements": elements,
        "appState": {"viewBackgroundColor": "#ffffff", "gridSize": None},
        "files": {},
    }
    return json.dumps(document, indent=2) + "\n"


def _add_heading(elements: list[dict[str, Any]], diagram: Diagram) -> None:
    width = int((diagram.columns - 1) * COLUMN_PITCH + BOX_WIDTH)
    elements.append(
        _text_element("title", diagram.title, TextLayout(0, -110, width, TITLE_FONT_SIZE, "left", INK))
    )
    elements.append(
        _text_element(
            "subtitle",
            diagram.subtitle,
            TextLayout(0, -72, width, SUBTITLE_FONT_SIZE, "left", MUTED),
        )
    )


def _add_box(elements: list[dict[str, Any]], box: Box, element_id: str) -> dict[str, Any]:
    x = box.column * COLUMN_PITCH
    y = box.row * ROW_PITCH
    label_id = f"{element_id}-label"

    rectangle = {
        **_shared_properties(element_id),
        "type": "rectangle",
        "x": x,
        "y": y,
        "width": BOX_WIDTH,
        "height": BOX_HEIGHT,
        "strokeColor": INK,
        "backgroundColor": FILL_BY_ACCENT[box.accent],
        "fillStyle": "solid",
        "strokeWidth": 2,
        "roundness": {"type": 3},
        "boundElements": [{"type": "text", "id": label_id}],
    }
    elements.append(rectangle)
    elements.append(
        {
            **_text_element(
                label_id,
                f"{box.title}\n{box.detail}",
                TextLayout(x + 12, y + 14, BOX_WIDTH - 24, LABEL_FONT_SIZE, "center", INK),
            ),
            "containerId": element_id,
        }
    )
    return rectangle


def _add_connection(
    elements: list[dict[str, Any]],
    connection: Connection,
    origin: dict[str, Any],
    target: dict[str, Any],
    element_id: str,
) -> None:
    start = _centre_of(origin)
    end = _centre_of(target)
    label_id = f"{element_id}-label"

    elements.append(
        {
            **_shared_properties(element_id),
            "type": "arrow",
            "x": start[0],
            "y": start[1],
            "width": abs(end[0] - start[0]),
            "height": abs(end[1] - start[1]),
            "strokeColor": STROKE_BY_RELATION[connection.relation],
            "backgroundColor": "transparent",
            "fillStyle": "solid",
            "strokeWidth": 2,
            "roundness": {"type": 2},
            "points": [[0, 0], [end[0] - start[0], end[1] - start[1]]],
            "startBinding": {"elementId": origin["id"], "focus": 0, "gap": 8},
            "endBinding": {"elementId": target["id"], "focus": 0, "gap": 8},
            "startArrowhead": None,
            "endArrowhead": "arrow",
            "boundElements": [{"type": "text", "id": label_id}],
        }
    )
    elements.append(
        {
            **_text_element(
                label_id,
                connection.label,
                TextLayout(
                    (start[0] + end[0]) / 2,
                    (start[1] + end[1]) / 2,
                    CONNECTION_LABEL_WIDTH,
                    CONNECTION_LABEL_FONT_SIZE,
                    "center",
                    STROKE_BY_RELATION[connection.relation],
                ),
            ),
            "containerId": element_id,
        }
    )
    _bind_arrow(origin, element_id)
    _bind_arrow(target, element_id)


def _centre_of(box: dict[str, Any]) -> tuple[float, float]:
    return (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)


def _bind_arrow(box: dict[str, Any], arrow_id: str) -> None:
    box["boundElements"] = [*box.get("boundElements", []), {"type": "arrow", "id": arrow_id}]


def _text_element(element_id: str, text: str, layout: TextLayout) -> dict[str, Any]:
    lines = text.split("\n")
    return {
        **_shared_properties(element_id),
        "type": "text",
        "x": layout.x,
        "y": layout.y,
        "width": layout.width,
        "height": len(lines) * layout.font_size * LINE_HEIGHT,
        "strokeColor": layout.colour,
        "backgroundColor": "transparent",
        "fillStyle": "solid",
        "strokeWidth": 1,
        "roundness": None,
        "text": text,
        "originalText": text,
        "fontSize": layout.font_size,
        "fontFamily": 1,
        "textAlign": layout.align,
        "verticalAlign": "middle",
        "lineHeight": LINE_HEIGHT,
        "autoResize": True,
        "containerId": None,
    }


def _shared_properties(element_id: str) -> dict[str, Any]:
    seed = _seed_from(element_id)
    return {
        "id": element_id,
        "angle": 0,
        "strokeStyle": "solid",
        "roughness": 1,
        "opacity": 100,
        "groupIds": [],
        "frameId": None,
        "seed": seed,
        "version": 1,
        "versionNonce": seed,
        "isDeleted": False,
        "boundElements": [],
        "updated": 1,
        "link": None,
        "locked": False,
    }


def _seed_from(element_id: str) -> int:
    seed = 0
    for character in element_id:
        seed = (seed * 31 + ord(character)) % 2147483647
    return seed
