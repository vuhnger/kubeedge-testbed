from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from testbed.topology import CLOUD_ROLE, EDGE_ROLE, TRAFFIC_ROLE_LABEL

from .cluster import (
    TRAFFIC_RECEIVER_POD_SELECTOR,
    WORKLOAD_NAMESPACE,
    KubectlClusterStateProbe,
)
from .disruptions import NetemDisruptor, PodChurnDisruptor, Sleeper
from .drivers import (
    KubectlOnCloudNode,
    NoTrafficDriver,
    ProbeDriver,
    RemoteShell,
    SpooledConvergenceCollector,
    SpooledMgenDriver,
    SpooledNodeMetricsCollector,
    SshNetemDriver,
)
from .plan import MgenTraffic, NoTraffic, PartitionCycle, PodChurnCycle, ProbeTraffic, Traffic
from .runner import Disruptor, TrafficDriver, utc_now


class WiringError(RuntimeError):
    pass


@dataclass(frozen=True)
class Environment:
    name: str
    ssh_user_by_node: dict[str, str]
    address_by_node: dict[str, str]
    data_interface_by_node: dict[str, str]
    node_by_traffic_role: dict[str, str]
    cloud_node: str
    edge_nodes: tuple[str, ...] = ()

    @property
    def jump_host(self) -> str:
        return f"{self.ssh_user_by_node[self.cloud_node]}@{self.address_by_node[self.cloud_node]}"

    def data_interface_of(self, node_name: str) -> str:
        try:
            return self.data_interface_by_node[node_name]
        except KeyError:
            raise WiringError(
                f"node '{node_name}' has no data interface in the {self.name} inventory"
            ) from None

    def node_with_traffic_role(self, traffic_role: str) -> str:
        try:
            return self.node_by_traffic_role[traffic_role]
        except KeyError:
            raise WiringError(
                f"the {self.name} topology declares no node with '{TRAFFIC_ROLE_LABEL}: {traffic_role}'"
            ) from None

    def remote_shell(self) -> RemoteShell:
        return RemoteShell(
            ssh_user_by_node=self.ssh_user_by_node,
            address_by_node=self.address_by_node,
            jump_host=self.jump_host,
        )

    def netem_driver(self) -> SshNetemDriver:
        return SshNetemDriver(shell=self.remote_shell())

    def disruptors(self, now: Callable[[], datetime], sleep: Sleeper) -> dict[str, Disruptor]:
        return {
            PartitionCycle.kind: NetemDisruptor(
                netem=self.netem_driver(),
                data_interface_of=self.data_interface_of,
                now=now,
            ),
            PodChurnCycle.kind: PodChurnDisruptor(
                kubectl=self.kubectl(),
                namespace=WORKLOAD_NAMESPACE,
                pod_selector=TRAFFIC_RECEIVER_POD_SELECTOR,
                now=now,
                sleep=sleep,
            ),
        }

    def traffic_driver(self, traffic: Traffic, run_id: str) -> TrafficDriver:
        match traffic:
            case MgenTraffic():
                return SpooledMgenDriver(
                    shell=self.remote_shell(),
                    sender_node=self.node_with_traffic_role("sender"),
                    receiver_node=self.node_with_traffic_role("receiver"),
                    protocol=traffic.protocol,
                    run_id=run_id,
                )
            case ProbeTraffic():
                return ProbeDriver(
                    shell=self.remote_shell(),
                    sender_node=self.node_with_traffic_role("sender"),
                    run_id=run_id,
                    now=utc_now,
                )
            case NoTraffic():
                return NoTrafficDriver()
            case _:
                raise WiringError(
                    f"the {self.name} environment has no driver for '{traffic.kind}' traffic; "
                    "a plan of that kind cannot be run until one is wired in"
                )

    def kubectl(self) -> KubectlOnCloudNode:
        return KubectlOnCloudNode(shell=self.remote_shell(), cloud_node=self.cloud_node)

    def cluster_state_probe(self) -> KubectlClusterStateProbe:
        traffic_nodes = tuple(sorted(set(self.node_by_traffic_role.values())))
        return KubectlClusterStateProbe(
            kubectl=self.kubectl(),
            shell=self.remote_shell(),
            traffic_nodes=traffic_nodes,
        )

    def node_metrics_collector(self) -> SpooledNodeMetricsCollector:
        return SpooledNodeMetricsCollector(
            shell=self.remote_shell(),
            nodes=self.edge_nodes,
        )

    def convergence_collector(self) -> SpooledConvergenceCollector:
        return SpooledConvergenceCollector(
            shell=self.remote_shell(),
            nodes=tuple(sorted(self.ssh_user_by_node)),
        )


def load_environment(repository_root: Path, name: str) -> Environment:
    inventory_directory = repository_root / "infra/ansible/inventory"
    static = _read_mapping(inventory_directory / f"{name}.static.yaml")
    addresses = _read_mapping(inventory_directory / f"{name}.addresses.yaml")

    hosts = _hosts_from_static(static)
    address_by_node = _addresses_from(addresses, hosts, name)

    cloud_nodes = [node for node, values in hosts.items() if values.get("testbed_role") == CLOUD_ROLE]
    if len(cloud_nodes) != 1:
        raise WiringError(f"the {name} inventory names {len(cloud_nodes)} cloud nodes, expected one")

    return Environment(
        name=name,
        ssh_user_by_node={node: values["ansible_user"] for node, values in hosts.items()},
        address_by_node=address_by_node,
        data_interface_by_node={
            node: values["testbed_data_interface"]
            for node, values in hosts.items()
            if values.get("testbed_data_interface")
        },
        node_by_traffic_role={
            (values.get("testbed_labels") or {})[TRAFFIC_ROLE_LABEL]: node
            for node, values in hosts.items()
            if TRAFFIC_ROLE_LABEL in (values.get("testbed_labels") or {})
        },
        cloud_node=cloud_nodes[0],
        edge_nodes=tuple(
            sorted(node for node, values in hosts.items() if values.get("testbed_role") == EDGE_ROLE)
        ),
    )


def _read_mapping(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise WiringError(f"{path} is missing; run 'uv run testbed generate' and 'terraform apply'")
    document = yaml.safe_load(path.read_text())
    if not isinstance(document, dict):
        raise WiringError(f"{path}: expected a mapping at the top level")
    return document


def _hosts_from_static(static: dict[str, Any]) -> dict[str, dict[str, Any]]:
    children = ((static.get("all") or {}).get("children")) or {}
    hosts: dict[str, dict[str, Any]] = {}
    for group in children.values():
        hosts.update((group or {}).get("hosts") or {})
    return hosts


def _addresses_from(
    addresses: dict[str, Any],
    hosts: dict[str, dict[str, Any]],
    name: str,
) -> dict[str, str]:
    declared = ((addresses.get("all") or {}).get("hosts")) or {}
    resolved: dict[str, str] = {}
    for node, values in hosts.items():
        address = (declared.get(node) or {}).get("ansible_host") or values.get("ansible_host")
        if not address:
            raise WiringError(f"the {name} inventory has no address for '{node}'")
        resolved[node] = address
    return resolved


def record_as_json(record: Any) -> str:
    return json.dumps(record, indent=2, sort_keys=True, default=str) + "\n"
