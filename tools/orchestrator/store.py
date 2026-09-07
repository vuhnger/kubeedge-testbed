from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from testbed.arms import DEFAULT_ARM

from .measurements import FlowSample, NodeSample, read_flow_samples, read_node_samples

logger = logging.getLogger(__name__)

SCHEMA_DIRECTORY = "experiments/schema"
PARTS_IN_A_COLLECTED_LOG_NAME = 3
ARM_BEFORE_ARMS_EXISTED = DEFAULT_ARM
TRAFFIC_KIND_BEFORE_KINDS_EXISTED = "mgen"
CYCLE_KIND_BEFORE_KINDS_EXISTED = "partition"


class StoreError(RuntimeError):
    pass


@dataclass(frozen=True)
class RunWindow:
    started_at: datetime
    finished_at: datetime | None

    def contains(self, observed_at: datetime) -> bool:
        if observed_at < self.started_at:
            return False
        return self.finished_at is None or observed_at <= self.finished_at


class Cursor(Protocol):
    def execute(self, statement: str, parameters: Sequence[Any] = ()) -> Any: ...

    def executemany(self, statement: str, parameters: Iterable[Sequence[Any]]) -> Any: ...


def apply_schema(cursor: Cursor, repository_root: Path) -> None:
    directory = repository_root / SCHEMA_DIRECTORY
    for statement_file in sorted(directory.glob("*.sql")):
        cursor.execute(statement_file.read_text())


def store_run(cursor: Cursor, results_directory: Path) -> str:
    record = _read_record(results_directory)
    run_id = record["run_id"]
    started_at = _parse(record["started_at"])

    cursor.execute("DELETE FROM experiment_run WHERE run_id = %s", (run_id,))
    cursor.execute(
        "INSERT INTO experiment_run "
        "(run_id, plan, environment, started_at, finished_at, arm, traffic_kind, protocol, "
        "git_revision, edge_image_tag) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            run_id,
            record["plan"],
            record["environment"],
            started_at,
            _parse(record["finished_at"]) if record.get("finished_at") else None,
            _arm_of(record),
            record.get("traffic_kind", TRAFFIC_KIND_BEFORE_KINDS_EXISTED),
            record.get("protocol"),
            record.get("git_revision"),
            record.get("edge_image_tag"),
        ),
    )

    cursor.executemany(
        "INSERT INTO run_window "
        "(run_id, repetition, target_node, impaired_at, recovered_at, kind, recovery_observed) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        [
            (
                run_id,
                cycle["repetition"],
                cycle["target_node"],
                _parse(cycle["impaired_at"]),
                _parse(cycle["recovered_at"]),
                cycle.get("kind", CYCLE_KIND_BEFORE_KINDS_EXISTED),
                bool(cycle.get("recovery_observed", False)),
            )
            for cycle in record.get("cycles") or []
        ],
    )

    _store_flow_samples(cursor, run_id, results_directory, started_at)
    _store_spools(cursor, run_id, results_directory, _window_of(record))
    return run_id


def _arm_of(record: dict[str, Any]) -> str:
    if "arm" in record:
        return record["arm"]
    logger.info(
        "%s predates arms and is stored as '%s', the only path that existed then",
        record["run_id"],
        ARM_BEFORE_ARMS_EXISTED,
    )
    return ARM_BEFORE_ARMS_EXISTED


def _store_spools(cursor: Cursor, run_id: str, results_directory: Path, window: RunWindow) -> None:
    for path in sorted(results_directory.glob("*.ndjson")):
        role = _role_from(path.name)
        reader = READER_BY_ROLE.get(role)
        if reader is None:
            raise StoreError(
                f"'{path.name}' has role '{role}', which no reader knows; the known roles are "
                f"{sorted(READER_BY_ROLE)}. Skipping it would drop a whole kind of measurement "
                "without a word"
            )
        reader(cursor, run_id, path, window)


def _window_of(record: dict[str, Any]) -> RunWindow:
    finished_at = record.get("finished_at")
    return RunWindow(
        started_at=_parse(record["started_at"]),
        finished_at=_parse(finished_at) if finished_at else None,
    )


def _store_flow_samples(cursor: Cursor, run_id: str, results_directory: Path, started_at: datetime) -> None:
    for path in sorted(results_directory.glob("*.log")):
        node = _node_from(path.name)
        samples = read_flow_samples(path, node, started_at.date())
        cursor.executemany(
            "INSERT INTO flow_sample "
            "(run_id, node, event, flow, sequence, occurred_at, size_bytes, protocol, destination) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [_flow_row(run_id, sample) for sample in samples],
        )


def _store_node_samples(cursor: Cursor, run_id: str, path: Path, window: RunWindow) -> None:
    stored = 0
    outside_the_window = 0
    for sample in read_node_samples(path):
        if not window.contains(sample.observed_at):
            outside_the_window += 1
            continue
        stored += 1
        cursor.execute(
            "INSERT INTO node_sample (run_id, node, observed_at, cpu_busy_jiffies, "
            "cpu_total_jiffies, memory_total_bytes, memory_available_bytes, storage_path, "
            "storage_total_bytes, storage_free_bytes) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            _node_row(run_id, sample),
        )
        cursor.executemany(
            "INSERT INTO process_sample (run_id, node, observed_at, process, process_count, "
            "memory_bytes, metric) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            [_process_row(run_id, sample, seen) for seen in sample.processes],
        )
        cursor.executemany(
            "INSERT INTO interface_sample (run_id, node, observed_at, interface, "
            "received_bytes, received_packets, received_drops, sent_bytes, sent_packets, "
            "sent_drops) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING",
            [_interface_row(run_id, sample, seen) for seen in sample.interfaces],
        )
    logger.info(
        "%s: stored %d node samples, left %d outside the run window",
        path.name,
        stored,
        outside_the_window,
    )


SpoolReader = Callable[[Cursor, str, Path, RunWindow], None]

READER_BY_ROLE: dict[str, SpoolReader] = {
    "metrics": _store_node_samples,
}


def _flow_row(run_id: str, sample: FlowSample) -> tuple[Any, ...]:
    return (
        run_id,
        sample.node,
        sample.event,
        sample.flow,
        sample.sequence,
        sample.occurred_at,
        sample.size_bytes,
        sample.protocol,
        sample.destination,
    )


def _node_row(run_id: str, sample: NodeSample) -> tuple[Any, ...]:
    return (
        run_id,
        sample.node,
        sample.observed_at,
        sample.cpu_busy_jiffies,
        sample.cpu_total_jiffies,
        sample.memory_total_bytes,
        sample.memory_available_bytes,
        sample.storage_path,
        sample.storage_total_bytes,
        sample.storage_free_bytes,
    )


def _process_row(run_id: str, sample: NodeSample, seen: dict[str, Any]) -> tuple[Any, ...]:
    return (
        run_id,
        sample.node,
        sample.observed_at,
        seen["name"],
        seen.get("processCount", 1),
        seen["memoryBytes"],
        seen.get("metric", "unknown"),
    )


def _interface_row(run_id: str, sample: NodeSample, seen: dict[str, Any]) -> tuple[Any, ...]:
    return (
        run_id,
        sample.node,
        sample.observed_at,
        seen["name"],
        seen["receivedBytes"],
        seen["receivedPackets"],
        seen["receivedDrops"],
        seen["sentBytes"],
        seen["sentPackets"],
        seen["sentDrops"],
    )


def _read_record(results_directory: Path) -> dict[str, Any]:
    manifest = results_directory / "run.json"
    if not manifest.exists():
        raise StoreError(f"{manifest} is missing, so this directory is not a finished run")
    return json.loads(manifest.read_text())


def _node_from(filename: str) -> str:
    return _node_and_role_from(filename)[0]


def _role_from(filename: str) -> str:
    return _node_and_role_from(filename)[1]


def _node_and_role_from(filename: str) -> tuple[str, str]:
    parts = filename.split(".")
    if len(parts) != PARTS_IN_A_COLLECTED_LOG_NAME or not all(parts):
        raise StoreError(
            f"'{filename}' does not name the node it came from; the collector writes "
            "<node>.<role>.<extension> so a sample can never be attributed to the wrong node"
        )
    return parts[0], parts[1]


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value)
