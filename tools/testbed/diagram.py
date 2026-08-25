from __future__ import annotations

import json
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

from .topology import CLOUD_ROLE, Node, Topology

SCENE_TYPE = "excalidraw"
SCENE_VERSION = 2
SCENE_SOURCE = "https://github.com/vuhnger/kubeedge-testbed"

NODE_WIDTH = 260
NODE_HEIGHT = 118
HORIZONTAL_GAP = 80
VERTICAL_GAP = 190
LABEL_FONT_SIZE = 16
EDGE_LABEL_FONT_SIZE = 12
LINE_HEIGHT = 1.25

INK = "#1d2733"
CLOUD_FILL = "#e7f0ee"
EDGE_FILL = "#fdf1e9"
TUNNEL_STROKE = "#1b6b5f"
CONTROL_STROKE = "#3f6f9f"

TRAFFIC_ROLE_LABEL = "testbed.thesis.uio.no/traffic-role"
CONTROL_CHANNEL_LABEL = "edgeHub to cloudHub\nwebsocket"
TUNNEL_LABEL = "EdgeMesh tunnel\nlibp2p"


@dataclass(frozen=True)
class Placement:
    x: float
    y: float
    fill: str


@dataclass(frozen=True)
class TextLayout:
    x: float
    y: float
    width: float
    font_size: int
    align: str


@dataclass
class Scene:
    elements: list[dict[str, Any]] = field(default_factory=list)

    def next_id(self) -> str:
        return f"element-{len(self.elements) + 1}"

    def add(self, element: dict[str, Any]) -> str:
        self.elements.append(element)
        return element["id"]

    def as_json(self) -> str:
        document = {
            "type": SCENE_TYPE,
            "version": SCENE_VERSION,
            "source": SCENE_SOURCE,
            "elements": self.elements,
            "appState": {"viewBackgroundColor": "#ffffff", "gridSize": None},
            "files": {},
        }
        return json.dumps(document, indent=2) + "\n"


def as_excalidraw_scene(topology: Topology) -> str:
    scene = Scene()
    cloud = topology.nodes_with_role(CLOUD_ROLE)[0]
    edges = [node for node in topology.nodes if node.is_edge]

    row_width = len(edges) * NODE_WIDTH + max(0, len(edges) - 1) * HORIZONTAL_GAP
    cloud_x = (row_width - NODE_WIDTH) / 2

    _title(scene, topology, row_width)
    cloud_box = _node_box(scene, cloud, Placement(cloud_x, 0, CLOUD_FILL), _cloud_description(topology))

    edge_boxes = [
        _node_box(
            scene,
            node,
            Placement(index * (NODE_WIDTH + HORIZONTAL_GAP), NODE_HEIGHT + VERTICAL_GAP, EDGE_FILL),
            _edge_description(node),
        )
        for index, node in enumerate(edges)
    ]

    for box in edge_boxes:
        _connection(scene, cloud_box, box, CONTROL_STROKE, CONTROL_CHANNEL_LABEL)

    for earlier, later in pairwise(edge_boxes):
        _connection(scene, earlier, later, TUNNEL_STROKE, TUNNEL_LABEL)

    return scene.as_json()


def _cloud_description(topology: Topology) -> str:
    advertise = topology.cluster.get("advertise_address") or "no advertise address yet"
    return f"cloud, {advertise}"


def _edge_description(node: Node) -> str:
    traffic_role = node.labels.get(TRAFFIC_ROLE_LABEL)
    interface = node.interfaces.get("data") or node.interfaces.get("control") or "no interface"
    memory = f"{node.resources.memory_mb} MB"
    described = f"{node.operating_system}, data on {interface}\n{memory}"
    if traffic_role:
        return f"{described}, {traffic_role}"
    return described


def _title(scene: Scene, topology: Topology, row_width: int) -> None:
    scene.add(
        _text_element(
            scene.next_id(),
            f"{topology.environment}: {len(topology.nodes)} nodes on {topology.provider}",
            TextLayout(x=0, y=-70, width=row_width, font_size=20, align="left"),
        )
    )


def _node_box(scene: Scene, node: Node, placement: Placement, description: str) -> str:
    x, y, fill = placement.x, placement.y, placement.fill
    box_id = scene.next_id()
    label_id = f"{box_id}-label"

    scene.add(
        {
            **_shared_properties(box_id),
            "type": "rectangle",
            "x": x,
            "y": y,
            "width": NODE_WIDTH,
            "height": NODE_HEIGHT,
            "strokeColor": INK,
            "backgroundColor": fill,
            "fillStyle": "solid",
            "strokeWidth": 2,
            "roundness": {"type": 3},
            "boundElements": [{"type": "text", "id": label_id}],
        }
    )
    scene.add(
        {
            **_text_element(
                label_id,
                f"{node.name}\n{description}",
                TextLayout(
                    x=x + 12,
                    y=y + 14,
                    width=NODE_WIDTH - 24,
                    font_size=LABEL_FONT_SIZE,
                    align="center",
                ),
            ),
            "containerId": box_id,
        }
    )
    return box_id


def _connection(scene: Scene, start: str, end: str, stroke: str, label: str) -> None:
    start_box = _element_by_id(scene, start)
    end_box = _element_by_id(scene, end)

    origin = _anchor_of(start_box)
    target = _anchor_of(end_box)
    arrow_id = scene.next_id()
    label_id = f"{arrow_id}-label"

    scene.add(
        {
            **_shared_properties(arrow_id),
            "type": "arrow",
            "x": origin[0],
            "y": origin[1],
            "width": abs(target[0] - origin[0]),
            "height": abs(target[1] - origin[1]),
            "strokeColor": stroke,
            "backgroundColor": "transparent",
            "fillStyle": "solid",
            "strokeWidth": 2,
            "roundness": {"type": 2},
            "points": [[0, 0], [target[0] - origin[0], target[1] - origin[1]]],
            "startBinding": {"elementId": start, "focus": 0, "gap": 8},
            "endBinding": {"elementId": end, "focus": 0, "gap": 8},
            "startArrowhead": None,
            "endArrowhead": "arrow",
            "boundElements": [{"type": "text", "id": label_id}],
        }
    )
    scene.add(
        {
            **_text_element(
                label_id,
                label,
                TextLayout(
                    x=(origin[0] + target[0]) / 2,
                    y=(origin[1] + target[1]) / 2,
                    width=150,
                    font_size=EDGE_LABEL_FONT_SIZE,
                    align="center",
                ),
            ),
            "containerId": arrow_id,
        }
    )
    _bind_to(start_box, arrow_id)
    _bind_to(end_box, arrow_id)


def _anchor_of(box: dict[str, Any]) -> tuple[float, float]:
    return (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)


def _bind_to(box: dict[str, Any], arrow_id: str) -> None:
    box["boundElements"] = [*box.get("boundElements", []), {"type": "arrow", "id": arrow_id}]


def _element_by_id(scene: Scene, element_id: str) -> dict[str, Any]:
    return next(element for element in scene.elements if element["id"] == element_id)


def _text_element(element_id: str, text: str, layout: TextLayout) -> dict[str, Any]:
    lines = text.split("\n")
    return {
        **_shared_properties(element_id),
        "type": "text",
        "x": layout.x,
        "y": layout.y,
        "width": layout.width,
        "height": len(lines) * layout.font_size * LINE_HEIGHT,
        "strokeColor": INK,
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
