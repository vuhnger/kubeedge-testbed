from __future__ import annotations

from pathlib import Path

import pytest
from testbed.diagram import cluster_diagram, promotion_pipeline_diagram
from testbed.promotion import environment_facts, promoted_by_a_workflow
from testbed.topology import load_topology

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TOPOLOGY_FILES = sorted((REPOSITORY_ROOT / "topology").glob("*.yaml"))


def every_diagram() -> list:
    topologies = [load_topology(source) for source in TOPOLOGY_FILES]
    facts = promoted_by_a_workflow([environment_facts(REPOSITORY_ROOT, topology) for topology in topologies])
    return [cluster_diagram(topology) for topology in topologies] + [promotion_pipeline_diagram(facts)]


DIAGRAMS = every_diagram()


@pytest.mark.parametrize("diagram", DIAGRAMS, ids=lambda diagram: diagram.name)
def test_every_connection_joins_two_boxes_that_exist(diagram) -> None:
    for connection in diagram.connections:
        assert diagram.box(connection.origin)
        assert diagram.box(connection.target)


def test_every_node_appears_with_the_interface_the_experiment_impairs() -> None:
    topology = load_topology(REPOSITORY_ROOT / "topology" / "staging.yaml")

    diagram = cluster_diagram(topology)

    for node in topology.nodes:
        assert diagram.box(node.name).title == node.name
    assert any("data on eth0" in box.detail for box in diagram.boxes), (
        "the diagram is there to say which link the partition cuts, so the data interface has "
        "to be on the box"
    )


def test_the_pipeline_only_holds_environments_a_workflow_feeds() -> None:
    topologies = [load_topology(source) for source in TOPOLOGY_FILES]

    facts = promoted_by_a_workflow([environment_facts(REPOSITORY_ROOT, topology) for topology in topologies])

    fed = {environment.environment for environment in facts}
    assert "staging" in fed
    assert "lab" not in fed, (
        "lab is physical hardware nobody promotes to, so drawing it in the pipeline would claim "
        "a release path that does not exist"
    )


def test_the_pipeline_says_which_plans_run_where() -> None:
    topologies = [load_topology(source) for source in TOPOLOGY_FILES]
    facts = promoted_by_a_workflow([environment_facts(REPOSITORY_ROOT, topology) for topology in topologies])

    diagram = promotion_pipeline_diagram(facts)

    assert "staging-repeated-partition" in diagram.box("staging-runs").detail, (
        "a pipeline picture that does not name the plans is not checkable against the repository"
    )
