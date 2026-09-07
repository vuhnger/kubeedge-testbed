from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .arms import DEFAULT_ARM, SUPPORTED_ARMS, ArmShape, shape_of

CLOUD_ROLE = "cloud"
EDGE_ROLE = "edge"
SUPPORTED_ROLES = (CLOUD_ROLE, EDGE_ROLE)
SUPPORTED_PROVIDERS = ("openstack", "physical")
SUPPORTED_OPERATING_SYSTEMS = ("openwrt", "debian")
TOPOLOGY_DIRECTORY_NAME = "topology"
SUPPORTED_IMAGE_VARIANTS = ("nrec-vm", "router")
TRAFFIC_ROLE_LABEL = "testbed.thesis.uio.no/traffic-role"
TRAFFIC_ROLES_THAT_MUST_APPEAR_TOGETHER = ("sender", "receiver")

REQUIRED_PLACEMENT_KEY_PER_PROVIDER = {
    "openstack": "flavor",
    "physical": "address",
}


class TopologyError(ValueError):
    pass


@dataclass(frozen=True)
class NodeResources:
    cpu_millicores: int
    memory_mb: int


@dataclass(frozen=True)
class Node:
    name: str
    role: str
    operating_system: str
    labels: Mapping[str, str]
    resources: NodeResources
    interfaces: Mapping[str, str]
    placement: Mapping[str, Any]

    @property
    def is_edge(self) -> bool:
        return self.role == EDGE_ROLE


@dataclass(frozen=True)
class Topology:
    environment: str
    provider: str
    source_path: Path
    ssh_key_pair: str
    ssh_user_by_os: Mapping[str, str]
    provider_settings: Mapping[str, Any]
    cluster: Mapping[str, Any]
    nodes: Sequence[Node]

    @property
    def arm(self) -> str:
        return str(self.cluster.get("arm", DEFAULT_ARM))

    @property
    def shape(self) -> ArmShape:
        return shape_of(self.arm)

    def nodes_with_role(self, role: str) -> Sequence[Node]:
        return [node for node in self.nodes if node.role == role]

    def ssh_user_for(self, node: Node) -> str:
        try:
            return self.ssh_user_by_os[node.operating_system]
        except KeyError:
            raise TopologyError(
                f"{self.source_path}: no ssh user configured for os "
                f"'{node.operating_system}' used by node '{node.name}'"
            ) from None


def load_topology(path: Path) -> Topology:
    document = yaml.safe_load(path.read_text())
    path = _repository_relative(path)
    if not isinstance(document, dict):
        raise TopologyError(f"{path}: expected a mapping at the top level")

    provider = required_string(document, "provider", path)
    if provider not in SUPPORTED_PROVIDERS:
        raise TopologyError(f"{path}: provider '{provider}' is not one of {SUPPORTED_PROVIDERS}")

    ssh_settings = document.get("ssh") or {}
    topology = Topology(
        environment=required_string(document, "environment", path),
        provider=provider,
        source_path=path,
        ssh_key_pair=str(ssh_settings.get("key_pair", "")),
        ssh_user_by_os=dict(ssh_settings.get("user_by_os") or {}),
        provider_settings=dict(document.get(provider) or {}),
        cluster=dict(document.get("cluster") or {}),
        nodes=tuple(_parse_node(entry, provider, path) for entry in document.get("nodes") or []),
    )

    _reject_duplicate_names(topology)
    _require_a_supported_arm(topology)
    _require_exactly_one_cloud_node(topology)
    _require_at_least_one_edge_node(topology)
    _require_every_traffic_role_to_have_its_counterpart(topology)
    for node in topology.nodes:
        topology.ssh_user_for(node)

    return topology


def _repository_relative(path: Path) -> Path:
    for ancestor in (Path.cwd(), *Path(path).resolve().parents):
        candidate = ancestor / TOPOLOGY_DIRECTORY_NAME
        if candidate.is_dir() and Path(path).resolve().is_relative_to(candidate):
            return Path(TOPOLOGY_DIRECTORY_NAME) / Path(path).resolve().relative_to(candidate)
    return path


def _parse_node(entry: Any, provider: str, path: Path) -> Node:
    if not isinstance(entry, dict):
        raise TopologyError(f"{path}: every entry under 'nodes' must be a mapping")

    name = required_string(entry, "name", path)
    role = required_string(entry, "role", path)
    if role not in SUPPORTED_ROLES:
        raise TopologyError(f"{path}: node '{name}' has role '{role}', expected one of {SUPPORTED_ROLES}")

    operating_system = required_string(entry, "os", path)
    if operating_system not in SUPPORTED_OPERATING_SYSTEMS:
        raise TopologyError(
            f"{path}: node '{name}' has os '{operating_system}', "
            f"expected one of {SUPPORTED_OPERATING_SYSTEMS}"
        )

    placement = dict(entry.get("placement") or {})
    required_placement_key = REQUIRED_PLACEMENT_KEY_PER_PROVIDER[provider]
    if required_placement_key not in placement:
        raise TopologyError(
            f"{path}: node '{name}' is missing placement.{required_placement_key}, "
            f"which provider '{provider}' requires"
        )

    image_variant = placement.get("image_variant")
    if image_variant is not None and image_variant not in SUPPORTED_IMAGE_VARIANTS:
        raise TopologyError(
            f"{path}: node '{name}' has placement.image_variant '{image_variant}', "
            f"expected one of {SUPPORTED_IMAGE_VARIANTS}"
        )

    resources = entry.get("resources") or {}
    return Node(
        name=name,
        role=role,
        operating_system=operating_system,
        labels=dict(entry.get("labels") or {}),
        resources=NodeResources(
            cpu_millicores=int(resources.get("cpu_millicores", 0)),
            memory_mb=int(resources.get("memory_mb", 0)),
        ),
        interfaces=dict(entry.get("interfaces") or {}),
        placement=placement,
    )


def required_string(
    document: Mapping[str, Any], key: str, path: Path, error: type[Exception] = TopologyError
) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value:
        raise error(f"{path}: '{key}' is required and must be a non-empty string")
    return value


def _reject_duplicate_names(topology: Topology) -> None:
    seen: set[str] = set()
    for node in topology.nodes:
        if node.name in seen:
            raise TopologyError(f"{topology.source_path}: node name '{node.name}' appears twice")
        seen.add(node.name)


def _require_a_supported_arm(topology: Topology) -> None:
    if topology.arm not in SUPPORTED_ARMS:
        raise TopologyError(
            f"{topology.source_path}: cluster.arm '{topology.arm}' is not one of {SUPPORTED_ARMS}"
        )


def _require_exactly_one_cloud_node(topology: Topology) -> None:
    cloud_nodes = topology.nodes_with_role(CLOUD_ROLE)
    if len(cloud_nodes) != 1:
        raise TopologyError(
            f"{topology.source_path}: expected exactly one node with role '{CLOUD_ROLE}', "
            f"found {len(cloud_nodes)}"
        )


def _require_at_least_one_edge_node(topology: Topology) -> None:
    if not topology.nodes_with_role(EDGE_ROLE):
        raise TopologyError(f"{topology.source_path}: expected at least one node with role '{EDGE_ROLE}'")


def _require_every_traffic_role_to_have_its_counterpart(topology: Topology) -> None:
    declared = {node.labels.get(TRAFFIC_ROLE_LABEL) for node in topology.nodes}
    missing = [role for role in TRAFFIC_ROLES_THAT_MUST_APPEAR_TOGETHER if role not in declared]
    if len(missing) == len(TRAFFIC_ROLES_THAT_MUST_APPEAR_TOGETHER):
        return
    if missing:
        raise TopologyError(
            f"{topology.source_path}: '{TRAFFIC_ROLE_LABEL}' declares "
            f"{sorted(role for role in declared if role)} but never {missing}; "
            "traffic cannot flow between pods that have no counterpart to schedule against"
        )
