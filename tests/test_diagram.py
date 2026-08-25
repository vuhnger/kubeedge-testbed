from __future__ import annotations

import json
from pathlib import Path

import pytest
from testbed.diagram import as_excalidraw_scene
from testbed.topology import load_topology

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TOPOLOGY_FILES = sorted((REPOSITORY_ROOT / "topology").glob("*.yaml"))


@pytest.mark.parametrize("source", TOPOLOGY_FILES, ids=lambda path: path.stem)
def test_every_topology_renders_a_scene_excalidraw_can_open(source: Path) -> None:
    scene = json.loads(as_excalidraw_scene(load_topology(source)))

    assert scene["type"] == "excalidraw"
    assert scene["elements"], "a topology always has at least a cloud node to draw"

    identifiers = [element["id"] for element in scene["elements"]]
    assert len(set(identifiers)) == len(identifiers), (
        "excalidraw silently drops the second element sharing an id, so a collision loses a "
        "node from the diagram without any error"
    )

    for element in scene["elements"]:
        for required in ("type", "x", "y", "width", "height", "seed", "version"):
            assert required in element, f"{element['type']} is missing '{required}'"


@pytest.mark.parametrize("source", TOPOLOGY_FILES, ids=lambda path: path.stem)
def test_the_scene_is_the_same_every_time_it_is_rendered(source: Path) -> None:
    topology = load_topology(source)

    assert as_excalidraw_scene(topology) == as_excalidraw_scene(topology), (
        "a random seed per element would make every run a diff, so the diagram could never be "
        "checked for drift the way the generated inventory is"
    )


def test_every_node_appears_with_the_interface_the_experiment_impairs() -> None:
    topology = load_topology(REPOSITORY_ROOT / "topology" / "staging.yaml")

    scene = as_excalidraw_scene(topology)

    for node in topology.nodes:
        assert node.name in scene
    assert "data on eth0" in scene, (
        "the diagram is there to say which link the partition cuts, so the data interface has "
        "to be on the box"
    )
