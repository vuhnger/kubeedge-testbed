from __future__ import annotations

import json
from pathlib import Path

import pytest
from testbed.diagram import cluster_diagram, promotion_pipeline_diagram
from testbed.excalidraw import as_excalidraw_scene
from testbed.promotion import environment_facts, promoted_by_a_workflow
from testbed.topology import load_topology

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TOPOLOGY_FILES = sorted((REPOSITORY_ROOT / "topology").glob("*.yaml"))


def every_diagram() -> list:
    topologies = [load_topology(source) for source in TOPOLOGY_FILES]
    facts = promoted_by_a_workflow(
        [environment_facts(REPOSITORY_ROOT, topology) for topology in topologies]
    )
    return [cluster_diagram(topology) for topology in topologies] + [
        promotion_pipeline_diagram(facts)
    ]


DIAGRAMS = every_diagram()


@pytest.mark.parametrize("diagram", DIAGRAMS, ids=lambda diagram: diagram.name)
def test_every_diagram_renders_a_scene_excalidraw_can_open(diagram) -> None:
    scene = json.loads(as_excalidraw_scene(diagram))

    assert scene["type"] == "excalidraw"
    assert scene["elements"], "a diagram always has at least one box to draw"

    identifiers = [element["id"] for element in scene["elements"]]
    assert len(set(identifiers)) == len(identifiers), (
        "excalidraw silently drops the second element sharing an id, so a collision loses a "
        "box from the diagram without any error"
    )

    for element in scene["elements"]:
        for required in ("type", "x", "y", "width", "height", "seed", "version"):
            assert required in element, f"{element['type']} is missing '{required}'"


@pytest.mark.parametrize("diagram", DIAGRAMS, ids=lambda diagram: diagram.name)
def test_the_scene_is_the_same_every_time_it_is_rendered(diagram) -> None:
    assert as_excalidraw_scene(diagram) == as_excalidraw_scene(diagram), (
        "a random seed per element would make every run a diff, so the diagram could never be "
        "checked for drift the way the generated inventory is"
    )


@pytest.mark.parametrize("diagram", DIAGRAMS, ids=lambda diagram: diagram.name)
def test_every_connection_joins_two_boxes_that_exist(diagram) -> None:
    for connection in diagram.connections:
        assert diagram.box(connection.origin)
        assert diagram.box(connection.target)


def test_every_node_appears_with_the_interface_the_experiment_impairs() -> None:
    topology = load_topology(REPOSITORY_ROOT / "topology" / "staging.yaml")

    scene = as_excalidraw_scene(cluster_diagram(topology))

    for node in topology.nodes:
        assert node.name in scene
    assert "data on eth0" in scene, (
        "the diagram is there to say which link the partition cuts, so the data interface has "
        "to be on the box"
    )


def test_the_pipeline_only_holds_environments_a_workflow_feeds() -> None:
    topologies = [load_topology(source) for source in TOPOLOGY_FILES]

    facts = promoted_by_a_workflow(
        [environment_facts(REPOSITORY_ROOT, topology) for topology in topologies]
    )

    fed = {environment.environment for environment in facts}
    assert "staging" in fed
    assert "lab" not in fed, (
        "lab is physical hardware nobody promotes to, so drawing it in the pipeline would claim "
        "a release path that does not exist"
    )


def test_the_pipeline_says_which_plans_run_where() -> None:
    topologies = [load_topology(source) for source in TOPOLOGY_FILES]
    facts = promoted_by_a_workflow(
        [environment_facts(REPOSITORY_ROOT, topology) for topology in topologies]
    )

    scene = as_excalidraw_scene(promotion_pipeline_diagram(facts))

    assert "staging-repeated-partition" in scene, (
        "a pipeline picture that does not name the plans is not checkable against the repository"
    )
