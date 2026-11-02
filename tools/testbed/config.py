from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

SSH_USER = {"cloud": "debian", "edge": "root"}
LABEL = "testbed.thesis.uio.no/"
ADDRESSES_FILE = "infra/ansible/inventory/exp.addresses.yaml"
DEFAULT_STACK = "edgemesh"


def read_versions(root: Path) -> dict:
    return yaml.safe_load((root / "versions.yaml").read_text())


def read_topology(root: Path) -> dict:
    topology = yaml.safe_load((root / "topology.yaml").read_text())
    roles = [node["role"] for node in topology["nodes"].values()]
    if roles.count("cloud") != 1 or set(roles) - set(SSH_USER):
        raise ValueError("topology.yaml needs exactly one cloud node and only cloud and edge roles")
    return topology


def cloud_node(topology: dict) -> str:
    return next(name for name, node in topology["nodes"].items() if node["role"] == "cloud")


def addresses_from_servers(servers: list[dict], topology: dict) -> dict[str, str]:
    nodes = topology["nodes"]
    ours = [server for server in servers if server["Name"] in nodes]
    names = [server["Name"] for server in ours]
    if len(set(names)) != len(names) or set(names) != set(nodes):
        raise ValueError(f"OpenStack lists {sorted(names)} for the nodes {sorted(nodes)}; run 'testbed up'")
    addresses = {}
    for server in ours:
        ipv4 = [address for address in server["Networks"].get(topology["network"], []) if ":" not in address]
        if not ipv4:
            raise ValueError(f"{server['Name']} has no IPv4 address on {topology['network']}")
        addresses[server["Name"]] = ipv4[0]
    return addresses


def read_addresses(root: Path, topology: dict) -> dict[str, str]:
    path = root / ADDRESSES_FILE
    addresses = (yaml.safe_load(path.read_text()) if path.exists() else None) or {}
    if set(topology["nodes"]) - set(addresses):
        raise ValueError(f"{path} lacks an address for a node; run 'uv run testbed up'")
    return {name: addresses[name] for name in topology["nodes"]}


def ansible_inventory(topology: dict, addresses: dict[str, str]) -> dict:
    def hosts(role: str) -> dict:
        return {
            name: {
                "ansible_host": addresses[name],
                "ansible_user": SSH_USER[role],
                "testbed_labels": {
                    LABEL + "role": role,
                    **({LABEL + "traffic-role": node["traffic"]} if "traffic" in node else {}),
                },
            }
            for name, node in topology["nodes"].items()
            if node["role"] == role
        }

    jump = f"{SSH_USER['cloud']}@{addresses[cloud_node(topology)]}"
    edge_vars = {"ansible_ssh_common_args": f"-o ProxyJump={jump} -o StrictHostKeyChecking=accept-new"}
    children = {"cloud": {"hosts": hosts("cloud")}, "edge": {"hosts": hosts("edge"), "vars": edge_vars}}
    return {"all": {"children": children}}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Partition(Strict):
    kind: Literal["partition"]
    node: str
    hold_seconds: int = Field(ge=15, le=600)
    recover_seconds: int = Field(ge=1)

    @property
    def longest_seconds(self) -> int:
        return self.hold_seconds + self.recover_seconds


class PodChurn(Strict):
    kind: Literal["pod-churn"]
    node: str
    pods: str
    ready_timeout_seconds: int = Field(ge=1)
    recover_seconds: int = Field(ge=1)

    @property
    def longest_seconds(self) -> int:
        return self.ready_timeout_seconds + self.recover_seconds


class Experiment(Strict):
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
        if self.traffic == "probe" and self.stack != DEFAULT_STACK:
            raise ValueError(f"the probe has no definition under stack '{self.stack}'")
        return self


def read_experiment(path: Path, topology: dict) -> Experiment:
    try:
        experiment = Experiment.model_validate(yaml.safe_load(path.read_text()))
    except ValidationError as error:
        raise ValueError(f"{path}: {error}") from error
    if experiment.fault and topology["nodes"].get(experiment.fault.node, {}).get("role") != "edge":
        raise ValueError(f"{path}: fault node '{experiment.fault.node}' is not an edge node")
    return experiment
