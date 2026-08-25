from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from itertools import pairwise

from .topology import CLOUD_ROLE, Node, Topology

TRAFFIC_ROLE_LABEL = "testbed.thesis.uio.no/traffic-role"
ENVIRONMENTS_NEEDED_FOR_A_PIPELINE = 2


class Accent(StrEnum):
    CLOUD = "cloud"
    EDGE = "edge"
    STAGING = "staging"
    EXPERIMENT = "experiment"
    SHARED = "shared"


class Relation(StrEnum):
    CONTROL_CHANNEL = "control-channel"
    SERVICE_TUNNEL = "service-tunnel"
    DEPLOYMENT = "deployment"
    PROMOTION = "promotion"


@dataclass(frozen=True)
class Box:
    identifier: str
    title: str
    detail: str
    column: float
    row: float
    accent: Accent


@dataclass(frozen=True)
class Connection:
    origin: str
    target: str
    label: str
    relation: Relation


@dataclass(frozen=True)
class Diagram:
    name: str
    title: str
    subtitle: str
    boxes: tuple[Box, ...]
    connections: tuple[Connection, ...]

    def box(self, identifier: str) -> Box:
        for box in self.boxes:
            if box.identifier == identifier:
                return box
        raise KeyError(f"diagram '{self.name}' has no box called '{identifier}'")

    @property
    def columns(self) -> float:
        return max(box.column for box in self.boxes) + 1

    @property
    def rows(self) -> float:
        return max(box.row for box in self.boxes) + 1


@dataclass(frozen=True)
class EnvironmentFacts:
    environment: str
    edge_node_count: int
    edge_node_limit: int | None
    deployed_layers: tuple[str, ...]
    experiment_plans: tuple[str, ...]
    receives_images_by: str


def cluster_diagram(topology: Topology) -> Diagram:
    cloud = topology.nodes_with_role(CLOUD_ROLE)[0]
    edges = [node for node in topology.nodes if node.is_edge]
    centre = (len(edges) - 1) / 2

    boxes = [
        Box(
            identifier=cloud.name,
            title=cloud.name,
            detail=_cloud_detail(topology, cloud),
            column=centre,
            row=0,
            accent=Accent.CLOUD,
        ),
        *(
            Box(
                identifier=node.name,
                title=node.name,
                detail=_edge_detail(node),
                column=float(index),
                row=1,
                accent=Accent.EDGE,
            )
            for index, node in enumerate(edges)
        ),
    ]

    connections = [
        Connection(
            origin=cloud.name,
            target=node.name,
            label="edgeHub to cloudHub\nwebsocket",
            relation=Relation.CONTROL_CHANNEL,
        )
        for node in edges
    ]
    connections += [
        Connection(
            origin=earlier.name,
            target=later.name,
            label="EdgeMesh tunnel\nlibp2p, no kube-proxy",
            relation=Relation.SERVICE_TUNNEL,
        )
        for earlier, later in pairwise(edges)
    ]

    return Diagram(
        name=f"{topology.environment}-cluster",
        title=f"{topology.environment}: {len(topology.nodes)} nodes on {topology.provider}",
        subtitle=(
            "The edge nodes run no kube-proxy, so a ClusterIP service reaches across them only "
            "through the EdgeMesh tunnel."
        ),
        boxes=tuple(boxes),
        connections=tuple(connections),
    )


def promotion_pipeline_diagram(facts: Sequence[EnvironmentFacts]) -> Diagram:
    if len(facts) < ENVIRONMENTS_NEEDED_FOR_A_PIPELINE:
        raise ValueError("a promotion pipeline needs at least two environments to run between")

    ordered = list(facts)
    boxes = [
        Box(
            identifier="build",
            title="push to main, then build-images",
            detail="one buildx run per commit, tagged sha-<short commit>",
            column=(len(ordered) - 1) / 2,
            row=0,
            accent=Accent.SHARED,
        )
    ]
    connections = []

    for position, environment in enumerate(ordered):
        accent = Accent.STAGING if position == 0 else Accent.EXPERIMENT
        boxes += _environment_column(environment, float(position), accent)
        connections += _environment_connections(environment)

    connections.append(
        Connection(
            origin="build",
            target=f"{ordered[0].environment}-overlay",
            label=ordered[0].receives_images_by,
            relation=Relation.DEPLOYMENT,
        )
    )
    connections += [
        Connection(
            origin=f"{earlier.environment}-overlay",
            target=f"{later.environment}-overlay",
            label=later.receives_images_by,
            relation=Relation.PROMOTION,
        )
        for earlier, later in pairwise(ordered)
    ]

    return Diagram(
        name="environment-pipeline",
        title=f"How a change reaches {' and then '.join(fact.environment for fact in ordered)}",
        subtitle=(
            "The image is built once. Every later environment retags the digest staging already "
            "ran, so nothing is rebuilt between measurements."
        ),
        boxes=tuple(boxes),
        connections=tuple(connections),
    )


def _environment_column(environment: EnvironmentFacts, column: float, accent: Accent) -> list[Box]:
    return [
        Box(
            identifier=f"{environment.environment}-overlay",
            title=f"workloads/overlays/{environment.environment}",
            detail="the image tag this environment is pinned to",
            column=column,
            row=1,
            accent=accent,
        ),
        Box(
            identifier=f"{environment.environment}-cluster",
            title=f"clusters/{environment.environment}",
            detail=_cluster_detail(environment),
            column=column,
            row=2,
            accent=accent,
        ),
        Box(
            identifier=f"{environment.environment}-runs",
            title=f"{environment.environment} experiments",
            detail=_plans_detail(environment),
            column=column,
            row=3,
            accent=accent,
        ),
    ]


def _environment_connections(environment: EnvironmentFacts) -> list[Connection]:
    return [
        Connection(
            origin=f"{environment.environment}-overlay",
            target=f"{environment.environment}-cluster",
            label="Flux reconciles",
            relation=Relation.DEPLOYMENT,
        ),
        Connection(
            origin=f"{environment.environment}-cluster",
            target=f"{environment.environment}-runs",
            label="orchestrator run",
            relation=Relation.DEPLOYMENT,
        ),
    ]


def _cluster_detail(environment: EnvironmentFacts) -> str:
    layers = ", ".join(environment.deployed_layers) if environment.deployed_layers else "nothing yet"
    nodes = f"{environment.edge_node_count} edge nodes"
    if environment.edge_node_limit:
        nodes = f"{nodes} of at most {environment.edge_node_limit}"
    return f"{layers}\n{nodes}"


def _plans_detail(environment: EnvironmentFacts) -> str:
    if not environment.experiment_plans:
        return "no experiment plan targets this environment yet"
    return "\n".join(environment.experiment_plans)


def _cloud_detail(topology: Topology, cloud: Node) -> str:
    advertise = topology.cluster.get("advertise_address") or "no advertise address yet"
    interface = cloud.interfaces.get("control") or "no interface"
    return f"{cloud.operating_system}, control on {interface}\ncloudHub advertises {advertise}"


def _edge_detail(node: Node) -> str:
    traffic_role = node.labels.get(TRAFFIC_ROLE_LABEL)
    interface = node.interfaces.get("data") or node.interfaces.get("control") or "no interface"
    described = f"{node.operating_system}, data on {interface}\n{node.resources.memory_mb} MB"
    if traffic_role:
        return f"{described}, {traffic_role}"
    return described
