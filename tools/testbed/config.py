from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

CLOUD_ROLE = "cloud"
EDGE_ROLE = "edge"
ROLE_LABEL = "testbed.thesis.uio.no/role"
TRAFFIC_ROLE_LABEL = "testbed.thesis.uio.no/traffic-role"
SSH_USER_BY_ROLE = {CLOUD_ROLE: "debian", EDGE_ROLE: "root"}
TOPOLOGY_FILE = "topology.yaml"
ADDRESSES_FILE = "infra/ansible/inventory/exp.addresses.yaml"
DEFAULT_STACK = "edgemesh"
PROBE_STACKS = ("edgemesh",)
SHORTEST_HOLD_SECONDS = 15
LONGEST_HOLD_SECONDS = 600


def read_versions(root: Path) -> dict:
    return yaml.safe_load((root / "versions.yaml").read_text())


def read_topology(root: Path) -> dict:
    topology = yaml.safe_load((root / TOPOLOGY_FILE).read_text())
    nodes = topology["nodes"]
    roles = [node.get("role") for node in nodes.values()]
    if roles.count(CLOUD_ROLE) != 1:
        raise ValueError(f"{TOPOLOGY_FILE}: expected exactly one node with role '{CLOUD_ROLE}'")
    if EDGE_ROLE not in roles:
        raise ValueError(f"{TOPOLOGY_FILE}: expected at least one node with role '{EDGE_ROLE}'")
    for name, node in nodes.items():
        if node.get("role") not in SSH_USER_BY_ROLE:
            raise ValueError(f"{TOPOLOGY_FILE}: node '{name}' has unknown role '{node.get('role')}'")
        if "flavor" not in node:
            raise ValueError(f"{TOPOLOGY_FILE}: node '{name}' is missing a flavor")
    traffic = {node.get("traffic") for node in nodes.values()}
    if ("sender" in traffic) != ("receiver" in traffic):
        raise ValueError(f"{TOPOLOGY_FILE}: 'traffic' has a sender or receiver without a counterpart")
    return topology


def cloud_node(topology: dict) -> str:
    return next(name for name, node in topology["nodes"].items() if node["role"] == CLOUD_ROLE)


def addresses_from_servers(servers: list[dict], topology: dict) -> dict[str, str]:
    nodes = topology["nodes"]
    names = [server["Name"] for server in servers if server["Name"] in nodes]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise ValueError(f"OpenStack lists {repeated} more than once; destroy the old stack first")
    missing = sorted(set(nodes) - set(names))
    if missing:
        raise ValueError(f"OpenStack has no server named {missing}; run 'uv run testbed up'")
    addresses = {}
    for server in servers:
        if server["Name"] in nodes:
            listed = server["Networks"].get(topology["network"], [])
            ipv4 = [
                address
                for address in listed
                if isinstance(ipaddress.ip_address(address), ipaddress.IPv4Address)
            ]
            if not ipv4:
                raise ValueError(f"{server['Name']} has no IPv4 address on {topology['network']}")
            addresses[server["Name"]] = ipv4[0]
    return addresses


def read_addresses(root: Path, topology: dict) -> dict[str, str]:
    path = root / ADDRESSES_FILE
    if not path.exists():
        raise ValueError(f"{path} is missing; run 'uv run testbed addresses'")
    addresses = yaml.safe_load(path.read_text()) or {}
    missing = sorted(set(topology["nodes"]) - set(addresses))
    if missing:
        raise ValueError(f"{path} has no address for {missing}; run 'uv run testbed addresses'")
    return {name: addresses[name] for name in topology["nodes"]}


def ansible_inventory(topology: dict, addresses: dict[str, str]) -> dict:
    def hosts(role: str) -> dict:
        return {
            name: {
                "ansible_host": addresses[name],
                "ansible_user": SSH_USER_BY_ROLE[role],
                "testbed_labels": {
                    ROLE_LABEL: role,
                    **({TRAFFIC_ROLE_LABEL: node["traffic"]} if "traffic" in node else {}),
                },
            }
            for name, node in topology["nodes"].items()
            if node["role"] == role
        }

    jump = f"{SSH_USER_BY_ROLE[CLOUD_ROLE]}@{addresses[cloud_node(topology)]}"
    edge_vars = {"ansible_ssh_common_args": f"-o ProxyJump={jump} -o StrictHostKeyChecking=accept-new"}
    return {
        "all": {
            "children": {
                CLOUD_ROLE: {"hosts": hosts(CLOUD_ROLE)},
                EDGE_ROLE: {"hosts": hosts(EDGE_ROLE), "vars": edge_vars},
            }
        }
    }


class Partition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["partition"]
    node: str
    hold_seconds: int = Field(ge=SHORTEST_HOLD_SECONDS, le=LONGEST_HOLD_SECONDS)
    recover_seconds: int = Field(ge=1)

    @property
    def longest_seconds(self) -> int:
        return self.hold_seconds + self.recover_seconds


class PodChurn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["pod-churn"]
    node: str
    pods: str
    ready_timeout_seconds: int = Field(ge=1)
    recover_seconds: int = Field(ge=1)

    @property
    def longest_seconds(self) -> int:
        return self.ready_timeout_seconds + self.recover_seconds


class Experiment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    stack: str
    traffic: Literal["probe", "mgen", "none"]
    repetitions: int = Field(default=1, ge=1)
    baseline_seconds: int = Field(default=0, ge=0)
    fault: Annotated[Partition | PodChurn, Field(discriminator="kind")] | None = None

    @model_validator(mode="after")
    def _is_something_a_run_can_measure(self) -> Experiment:
        if self.traffic == "none":
            if self.fault or self.repetitions != 1 or self.baseline_seconds < 1:
                raise ValueError("an idle experiment takes a baseline_seconds and nothing else")
        elif not self.fault:
            raise ValueError(f"{self.traffic} traffic needs a fault to measure")
        if self.traffic == "probe" and self.stack not in PROBE_STACKS:
            raise ValueError(f"the probe has no definition under stack '{self.stack}'")
        return self


def read_experiment(path: Path, topology: dict) -> Experiment:
    try:
        experiment = Experiment.model_validate(yaml.safe_load(path.read_text()))
    except ValidationError as error:
        raise ValueError(f"{path}: {error}") from error
    if experiment.fault and topology["nodes"].get(experiment.fault.node, {}).get("role") != EDGE_ROLE:
        raise ValueError(f"{path}: fault node '{experiment.fault.node}' is not an edge node")
    return experiment
