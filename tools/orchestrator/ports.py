from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from .plan import Cycle, Impairment


class ImpairmentDriver(Protocol):
    def apply(
        self,
        node_name: str,
        interface: str,
        impairment: Impairment,
        restore_after_seconds: int,
    ) -> None: ...

    def clear(self, node_name: str, interface: str) -> None: ...


@dataclass(frozen=True)
class Outage:
    began_at: datetime
    ended_at: datetime
    end_was_observed: bool


class Disruptor(Protocol):
    def disrupt(self, cycle: Cycle) -> Outage: ...

    def restore(self, target_node: str) -> None: ...


@dataclass(frozen=True)
class ClusterState:
    edgemesh_agents_desired: int
    edgemesh_agents_ready: int
    nodes_still_running_edgemesh: tuple[str, ...]
    traffic_pods_on_host_network: bool
    deployed_revision: str | None
    edge_image: str | None


class ClusterStateProbe(Protocol):
    def observe(self) -> ClusterState: ...


class TrafficDriver(Protocol):
    def start(self, script_name: str, duration_seconds: int) -> None: ...

    def stop(self) -> None: ...

    def packets_sent(self) -> int: ...

    def packets_received(self) -> int: ...

    def collect_logs(self, destination_directory: str) -> list[str]: ...


class NodeMetricsCollector(Protocol):
    def collect(self, destination_directory: str) -> list[str]: ...


class Sleeper(Protocol):
    def __call__(self, seconds: float) -> None: ...
