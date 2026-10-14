from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from analysis.observations import ResourceSample, RunObservations
from orchestrator import drivers
from orchestrator.drivers import RemoteShell
from orchestrator.wiring import Environment

MINIMAL_PLAN = {
    "name": "unit",
    "environment": "staging",
    "repetitions": 2,
    "traffic": {"script": "constant-udp.mgn", "protocol": "UDP", "duration_seconds": 60},
    "cycles": [
        {
            "target_node": "staging-edge-2",
            "hold_seconds": 5,
            "recover_seconds": 5,
            "impairment": {"loss_percent": 100},
        }
    ],
}

MINIMAL_MANIFEST = {
    "run_id": "unit",
    "plan": "unit",
    "environment": "staging",
    "arm": "edgemesh",
    "traffic_kind": "mgen",
    "started_at": "2026-08-25T06:28:07+00:00",
    "finished_at": "2026-08-25T06:29:07+00:00",
    "cycles": [],
}

RemoteCommandAnswer = Callable[[list[str], int], str]

START = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)


def write_plan(directory: Path, document: dict) -> Path:
    path = directory / "unit.yaml"
    path.write_text(yaml.safe_dump(document))
    return path


def write_manifest(directory: Path, **overrides) -> Path:
    path = directory / "run.json"
    path.write_text(json.dumps({**MINIMAL_MANIFEST, **overrides}))
    return path


def a_remote_shell(*node_names: str, jump_host: str | None = None) -> RemoteShell:
    return RemoteShell(
        ssh_user_by_node=dict.fromkeys(node_names, "root"),
        address_by_node={
            node_name: f"10.0.0.{host_number}" for host_number, node_name in enumerate(node_names, start=2)
        },
        jump_host=jump_host,
    )


def an_environment(**overrides) -> Environment:
    return Environment(
        **{
            "name": "unit",
            "ssh_user_by_node": {"unit-cloud-1": "debian"},
            "address_by_node": {"unit-cloud-1": "10.0.0.1"},
            "data_interface_by_node": {},
            "node_by_traffic_role": {},
            "cloud_node": "unit-cloud-1",
            **overrides,
        }
    )


def a_netem_driver(
    monkeypatch,
    answers: RemoteCommandAnswer,
    *,
    jump_host: str | None = None,
    **settings,
) -> drivers.SshNetemDriver:
    monkeypatch.setattr(drivers, "run_command", answers)
    return drivers.SshNetemDriver(shell=a_remote_shell("edge", jump_host=jump_host), **settings)


def a_spooled_mgen_driver(
    monkeypatch,
    answers: RemoteCommandAnswer,
    protocol: str = "UDP",
    **settings,
) -> drivers.SpooledMgenDriver:
    monkeypatch.setattr(drivers, "run_command", answers)
    return drivers.SpooledMgenDriver(
        shell=a_remote_shell("sender", "receiver"),
        sender_node="sender",
        receiver_node="receiver",
        protocol=protocol,
        **settings,
    )


def resource_samples(started_at: datetime, **overrides) -> tuple[ResourceSample, ...]:
    def sample_at(index: int) -> ResourceSample:
        fields = {
            "node": "edge",
            "observed_at": started_at + timedelta(seconds=index * 5),
            "cpu_busy_jiffies": index * 20,
            "cpu_total_jiffies": index * 500,
            "memory_total_bytes": 2_000_000_000,
            "memory_available_bytes": 1_400_000_000,
        }
        for field_name, override in overrides.items():
            fields[field_name] = override(index) if callable(override) else override
        return ResourceSample(**fields)

    return tuple(sample_at(index) for index in range(1, 9))


def an_observation(**overrides) -> RunObservations:
    return RunObservations(
        **{"run_id": "unit", "plan": "unit", "environment": "unit", "started_at": START, **overrides}
    )


class FrozenClock:
    def __init__(self) -> None:
        self._now = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)

    def __call__(self) -> datetime:
        return self._now


class RecordingCursor:
    def __init__(self) -> None:
        self.rows: list[tuple[str, tuple]] = []
        self.executions: list[tuple[str, int]] = []

    def execute(self, statement: str, parameters=()) -> None:
        self.executions.append((statement, 1))
        self.rows.append((statement, tuple(parameters)))

    def executemany(self, statement: str, parameters) -> None:
        rows = [tuple(row) for row in parameters]
        self.executions.append((statement, len(rows)))
        self.rows.extend((statement, row) for row in rows)


class AnsweringCursor:
    def __init__(self, rows_by_query: dict[str, list[tuple]]) -> None:
        self._rows_by_query = rows_by_query
        self._last_query = ""
        self.executed: list[tuple[str, tuple[object, ...]]] = []

    def execute(self, query: str, parameters: tuple[object, ...] = ()) -> None:
        self._last_query = query
        self.executed.append((query, parameters))

    def fetchall(self) -> list[tuple]:
        return self._rows_by_query.get(self._last_query, [])
