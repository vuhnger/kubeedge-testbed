from __future__ import annotations

from typing import Protocol

from .plan import Impairment


class ImpairmentDriver(Protocol):
    def apply(
        self,
        node_name: str,
        interface: str,
        impairment: Impairment,
        restore_after_seconds: int,
    ) -> None: ...

    def clear(self, node_name: str, interface: str) -> None: ...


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
