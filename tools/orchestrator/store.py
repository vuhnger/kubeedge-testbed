from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import astuple, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from testbed.arms import DEFAULT_ARM

from .measurements import (
    NodeSample,
    ProbeSample,
    StateSample,
    read_flow_samples,
    read_node_samples,
    read_probe_samples,
    read_state_samples,
)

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
        _, role = _node_and_role_from(path.name)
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
        node, _ = _node_and_role_from(path.name)
        samples = read_flow_samples(path, node, started_at.date())
        cursor.executemany(
            "INSERT INTO flow_sample "
            "(run_id, node, event, flow, sequence, occurred_at, size_bytes, protocol, destination) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [(run_id, *astuple(sample)) for sample in samples],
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


def _store_probe_samples(cursor: Cursor, run_id: str, path: Path, _window: RunWindow) -> None:
    stored = 0
    for sample in read_probe_samples(path):
        stored += 1
        cursor.execute(
            "INSERT INTO probe_sample (run_id, node, sequence, sent_at, monotonic_millis, "
            "transport, target_name, target_port, dns_server, dns_addresses, dns_latency_millis, "
            "dns_error_class, connect_address, connect_latency_millis, connect_error_class, "
            "response_latency_millis, response_error_class, responder_pod, responder_ip, "
            "responder_node, total_latency_millis, outcome, failed_phase) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "%s, %s, %s, %s) ON CONFLICT DO NOTHING",
            _probe_row(run_id, sample),
        )
    logger.info("%s: stored %d probe samples (the probe file is per-run)", path.name, stored)


def _store_state_samples(cursor: Cursor, run_id: str, path: Path, window: RunWindow) -> None:
    stored = 0
    outside_the_window = 0
    for sample in read_state_samples(path):
        if not window.contains(sample.observed_at):
            outside_the_window += 1
            continue
        stored += 1
        cursor.execute(
            "INSERT INTO state_sample (run_id, node, layer, observed_at, monotonic_millis, "
            "latency_millis, error_class, environment, service_namespace, service_name, "
            "service_port, version, item_count, truncated) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING",
            _state_row(run_id, sample),
        )
        _store_state_items(cursor, run_id, sample)
    logger.info(
        "%s: stored %d state samples, left %d outside the run window",
        path.name,
        stored,
        outside_the_window,
    )


def _store_state_items(cursor: Cursor, run_id: str, sample: StateSample) -> None:
    inserter = _ITEM_INSERTER_BY_LAYER.get(sample.layer)
    if inserter is None:
        return
    inserter(cursor, run_id, sample)


def _insert_dns_answers(cursor: Cursor, run_id: str, sample: StateSample) -> None:
    cursor.executemany(
        "INSERT INTO dns_answer (run_id, node, layer, observed_at, ordinal, address) "
        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        [(*_item_key(run_id, sample, ordinal), item.address) for ordinal, item in enumerate(sample.items)],
    )


def _insert_endpoint_addresses(cursor: Cursor, run_id: str, sample: StateSample) -> None:
    cursor.executemany(
        "INSERT INTO endpoint_address (run_id, node, layer, observed_at, ordinal, address, pod, "
        "endpoint_node, ready) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        [
            (*_item_key(run_id, sample, ordinal), item.address, item.pod, item.endpoint_node, item.ready)
            for ordinal, item in enumerate(sample.items)
        ],
    )


def _insert_mesh_peers(cursor: Cursor, run_id: str, sample: StateSample) -> None:
    cursor.executemany(
        "INSERT INTO mesh_peer (run_id, node, layer, observed_at, ordinal, peer, peer_port, "
        "direction, tx_queue_bytes, rx_queue_bytes, retransmits) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        [
            (
                *_item_key(run_id, sample, ordinal),
                item.peer,
                item.peer_port,
                item.direction,
                item.tx_queue_bytes,
                item.rx_queue_bytes,
                item.retransmits,
            )
            for ordinal, item in enumerate(sample.items)
        ],
    )


def _insert_conntrack_entries(cursor: Cursor, run_id: str, sample: StateSample) -> None:
    cursor.executemany(
        "INSERT INTO conntrack_entry (run_id, node, layer, observed_at, ordinal, protocol, state, "
        "timeout_seconds, original_source, original_source_port, original_destination, "
        "original_destination_port, reply_source, reply_source_port, reply_destination, "
        "reply_destination_port, unreplied, assured) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT DO NOTHING",
        [
            (
                *_item_key(run_id, sample, ordinal),
                item.protocol,
                item.state,
                item.timeout_seconds,
                item.original_source,
                item.original_source_port,
                item.original_destination,
                item.original_destination_port,
                item.reply_source,
                item.reply_source_port,
                item.reply_destination,
                item.reply_destination_port,
                item.unreplied,
                item.assured,
            )
            for ordinal, item in enumerate(sample.items)
        ],
    )


def _item_key(run_id: str, sample: StateSample, ordinal: int) -> tuple[Any, ...]:
    return (run_id, sample.node, sample.layer, sample.observed_at, ordinal)


def _probe_row(run_id: str, sample: ProbeSample) -> tuple[Any, ...]:
    return (
        run_id,
        sample.node,
        sample.sequence,
        sample.sent_at,
        sample.monotonic_millis,
        sample.transport,
        sample.target_name,
        sample.target_port,
        sample.dns_server,
        list(sample.dns_addresses),
        sample.dns_latency_millis,
        sample.dns_error_class,
        sample.connect_address,
        sample.connect_latency_millis,
        sample.connect_error_class,
        sample.response_latency_millis,
        sample.response_error_class,
        sample.responder_pod,
        sample.responder_ip,
        sample.responder_node,
        sample.total_latency_millis,
        sample.outcome,
        sample.failed_phase,
    )


def _state_row(run_id: str, sample: StateSample) -> tuple[Any, ...]:
    return (
        run_id,
        sample.node,
        sample.layer,
        sample.observed_at,
        sample.monotonic_millis,
        sample.latency_millis,
        sample.error_class,
        sample.environment,
        sample.service_namespace,
        sample.service_name,
        sample.service_port,
        sample.version,
        sample.item_count,
        sample.truncated,
    )


SpoolReader = Callable[[Cursor, str, Path, RunWindow], None]

READER_BY_ROLE: dict[str, SpoolReader] = {
    "metrics": _store_node_samples,
    "probe": _store_probe_samples,
    "convergence": _store_state_samples,
}

_ITEM_INSERTER_BY_LAYER: dict[str, Callable[[Cursor, str, StateSample], None]] = {
    "dns": _insert_dns_answers,
    "endpoints": _insert_endpoint_addresses,
    "mesh": _insert_mesh_peers,
    "conntrack": _insert_conntrack_entries,
}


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
