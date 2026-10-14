from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import psycopg

logger = logging.getLogger(__name__)

PARTS_IN_A_LOG_NAME = 3
MIDNIGHT_JUMP = timedelta(hours=12)
MGEN_LINE = re.compile(r"^(\d{2}:\d{2}:\d{2}\.\d+)\s+(SEND|RECV)\s+(.*)$")
MGEN_FIELD = re.compile(r"(\w+)>(\S+)")


class StoreError(RuntimeError):
    pass


@contextmanager
def database_cursor() -> Iterator[Any]:
    password = os.environ.get("TESTBED_DATABASE_PASSWORD")
    if not password:
        raise StoreError(
            "TESTBED_DATABASE_PASSWORD is not set; read it from the cluster with "
            "'kubectl -n testbed-system get secret postgres-credentials "
            "-o jsonpath={.data.password} | base64 -d'"
        )
    with psycopg.connect(
        host=os.environ.get("TESTBED_DATABASE_HOST", "127.0.0.1"),
        port=int(os.environ.get("TESTBED_DATABASE_PORT", "5432")),
        dbname="testbed",
        user="testbed",
        password=password,
        connect_timeout=10,
    ) as opened:
        with opened.cursor() as cursor:
            yield cursor
        opened.commit()


def apply_schema(cursor: Any, repository_root: Path) -> None:
    for statement_file in sorted((repository_root / "experiments/schema").glob("*.sql")):
        cursor.execute(statement_file.read_text())


def store_run(cursor: Any, results_directory: Path) -> str:
    manifest = results_directory / "run.json"
    if not manifest.exists():
        raise StoreError(f"{manifest} is missing, so this directory is not a finished run")
    record = json.loads(manifest.read_text())
    run_id = record["run_id"]
    started_at = datetime.fromisoformat(record["started_at"])
    finished_at = datetime.fromisoformat(record["finished_at"]) if record.get("finished_at") else None

    def inside_run(moment: datetime) -> bool:
        return moment >= started_at and (finished_at is None or moment <= finished_at)

    cursor.execute("DELETE FROM experiment_run WHERE run_id = %s", (run_id,))
    _insert(
        cursor,
        "experiment_run",
        "run_id, plan, environment, started_at, finished_at, arm, traffic_kind, protocol, "
        "git_revision, edge_image_tag",
        [
            (
                run_id,
                record["plan"],
                record["environment"],
                started_at,
                finished_at,
                record["arm"],
                record["traffic_kind"],
                record.get("protocol"),
                record.get("git_revision"),
                record.get("edge_image_tag"),
            )
        ],
        conflict="",
    )
    _insert(
        cursor,
        "run_window",
        "run_id, repetition, target_node, impaired_at, recovered_at, kind, recovery_observed",
        [
            (
                run_id,
                cycle["repetition"],
                cycle["target_node"],
                datetime.fromisoformat(cycle["impaired_at"]),
                datetime.fromisoformat(cycle["recovered_at"]),
                cycle["kind"],
                cycle["recovery_observed"],
            )
            for cycle in record.get("cycles") or []
        ],
        conflict="",
    )
    for path in sorted(results_directory.glob("*.log")):
        node = _node_and_role(path.name)[0]
        _insert(
            cursor,
            "flow_sample",
            "run_id, node, event, flow, sequence, occurred_at, size_bytes, protocol, destination",
            [(run_id, node, *row) for row in _flow_rows(path, started_at.date())],
            conflict="",
        )
    readers = {"metrics": _node_samples, "probe": _probe_samples, "convergence": _state_samples}
    for path in sorted(results_directory.glob("*.ndjson")):
        role = _node_and_role(path.name)[1]
        if role not in readers:
            raise StoreError(
                f"'{path.name}' has role '{role}', which no reader knows; the known roles are "
                f"{sorted(readers)}. Skipping it would drop a whole kind of measurement without a word"
            )
        readers[role](cursor, run_id, path, inside_run)
    return run_id


def _insert(
    cursor: Any, table: str, columns: str, rows: list[tuple], conflict: str = " ON CONFLICT DO NOTHING"
) -> None:
    if rows:
        placeholders = ", ".join(["%s"] * len(rows[0]))
        cursor.executemany(f"INSERT INTO {table} ({columns}) VALUES ({placeholders}){conflict}", rows)


def _node_and_role(filename: str) -> tuple[str, str]:
    parts = filename.split(".")
    if len(parts) != PARTS_IN_A_LOG_NAME or not all(parts):
        raise StoreError(
            f"'{filename}' does not name the node it came from; the collector writes "
            "<node>.<role>.<extension> so a sample can never be attributed to the wrong node"
        )
    return parts[0], parts[1]


def _flow_rows(path: Path, run_date: date) -> Iterator[tuple]:
    previous = None
    for line in path.read_text(errors="replace").splitlines():
        match = MGEN_LINE.match(line.strip())
        if not match:
            continue
        occurred_at = datetime.combine(run_date, time.fromisoformat(match[1]), tzinfo=UTC)
        if previous is not None and previous - occurred_at >= MIDNIGHT_JUMP:
            occurred_at += timedelta(days=1)
        previous = occurred_at
        fields = dict(MGEN_FIELD.findall(match[3]))
        yield (
            match[2],
            _integer(fields.get("flow", 0)),
            _integer(fields.get("seq")),
            occurred_at,
            _integer(fields.get("size")),
            fields.get("proto"),
            fields.get("dst"),
        )


def _integer(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _json_lines(path: Path, kind: str | None = None) -> Iterator[dict]:
    for line in path.read_text(errors="replace").splitlines():
        try:
            document = json.loads(line)
        except json.JSONDecodeError:
            continue
        if kind and document.get("kind") != kind:
            raise StoreError(
                f"{path.name} holds a '{document.get('kind')}' line where the reader expects '{kind}'; "
                "storing it under the wrong table would silently mislabel a whole measurement"
            )
        yield document


def _node_samples(cursor: Any, run_id: str, path: Path, inside_run: Callable[[datetime], bool]) -> None:
    nodes, processes, interfaces = [], [], []
    for document in _json_lines(path):
        observed_at = datetime.fromisoformat(document["observedAt"])
        if not inside_run(observed_at):
            continue
        key = (run_id, document["nodeName"], observed_at)
        storage = document.get("storage") or {}
        has_storage = bool(storage.get("totalBytes"))
        nodes.append(
            (
                *key,
                document["cpuBusyJiffies"],
                document["cpuTotalJiffies"],
                document["memoryTotalBytes"],
                document["memoryAvailableBytes"],
                storage.get("path") if has_storage else None,
                storage["totalBytes"] if has_storage else None,
                storage.get("freeBytes") if has_storage else None,
            )
        )
        processes += [
            (
                *key,
                seen["name"],
                seen.get("processCount", 1),
                seen["memoryBytes"],
                seen.get("metric", "unknown"),
            )
            for seen in document.get("processes") or ()
        ]
        interfaces += [
            (
                *key,
                seen["name"],
                seen["receivedBytes"],
                seen["receivedPackets"],
                seen["receivedDrops"],
                seen["sentBytes"],
                seen["sentPackets"],
                seen["sentDrops"],
            )
            for seen in document.get("interfaces") or ()
        ]
    _insert(
        cursor,
        "node_sample",
        "run_id, node, observed_at, cpu_busy_jiffies, cpu_total_jiffies, memory_total_bytes, "
        "memory_available_bytes, storage_path, storage_total_bytes, storage_free_bytes",
        nodes,
    )
    _insert(
        cursor,
        "process_sample",
        "run_id, node, observed_at, process, process_count, memory_bytes, metric",
        processes,
    )
    _insert(
        cursor,
        "interface_sample",
        "run_id, node, observed_at, interface, received_bytes, received_packets, received_drops, "
        "sent_bytes, sent_packets, sent_drops",
        interfaces,
    )
    logger.info("%s: stored %d node samples", path.name, len(nodes))


def _probe_samples(cursor: Any, run_id: str, path: Path, _inside_run: Callable[[datetime], bool]) -> None:
    rows = []
    for document in _json_lines(path, "probe"):
        target = document.get("target") or {}
        dns = document.get("dns") or {}
        connect = document.get("connect") or {}
        response = document.get("response") or {}
        responder = response.get("responder") or {}
        rows.append(
            (
                run_id,
                document["nodeName"],
                document["sequence"],
                datetime.fromisoformat(document["sentAt"]),
                document["monotonicMillis"],
                document["transport"],
                target.get("name", ""),
                target.get("port"),
                target.get("dnsServer", ""),
                list(dns.get("addresses") or ()),
                dns.get("latencyMillis"),
                dns.get("errorClass", ""),
                connect.get("address", ""),
                connect.get("latencyMillis"),
                connect.get("errorClass", ""),
                response.get("latencyMillis"),
                response.get("errorClass", ""),
                responder.get("podName", ""),
                responder.get("podIP", ""),
                responder.get("nodeName", ""),
                document.get("totalLatencyMillis"),
                document["outcome"],
                document.get("failedPhase", ""),
            )
        )
    _insert(
        cursor,
        "probe_sample",
        "run_id, node, sequence, sent_at, monotonic_millis, transport, target_name, target_port, "
        "dns_server, dns_addresses, dns_latency_millis, dns_error_class, connect_address, "
        "connect_latency_millis, connect_error_class, response_latency_millis, response_error_class, "
        "responder_pod, responder_ip, responder_node, total_latency_millis, outcome, failed_phase",
        rows,
    )
    logger.info("%s: stored %d probe samples", path.name, len(rows))


def _flow_ends(side: dict) -> tuple:
    return (
        side.get("source", ""),
        side.get("sourcePort"),
        side.get("destination", ""),
        side.get("destinationPort"),
    )


STATE_ITEMS = {
    "dns": ("dns_answer", "address", lambda item: (item.get("address", ""),)),
    "endpoints": (
        "endpoint_address",
        "address, pod, endpoint_node, ready",
        lambda item: (
            item.get("address", ""),
            item.get("pod", ""),
            item.get("endpointNode", ""),
            bool(item.get("ready")),
        ),
    ),
    "mesh": (
        "mesh_peer",
        "peer, peer_port, direction, tx_queue_bytes, rx_queue_bytes, retransmits",
        lambda item: (
            item.get("peer", ""),
            item.get("peerPort"),
            item.get("direction", ""),
            item.get("txQueueBytes"),
            item.get("rxQueueBytes"),
            item.get("retransmits"),
        ),
    ),
    "conntrack": (
        "conntrack_entry",
        "protocol, state, timeout_seconds, original_source, original_source_port, "
        "original_destination, original_destination_port, reply_source, reply_source_port, "
        "reply_destination, reply_destination_port, unreplied, assured",
        lambda item: (
            item.get("protocol", ""),
            item.get("state", ""),
            item.get("timeoutSeconds"),
            *_flow_ends(item.get("original") or {}),
            *_flow_ends(item.get("reply") or {}),
            bool(item.get("unreplied")),
            bool(item.get("assured")),
        ),
    ),
}


def _state_samples(cursor: Any, run_id: str, path: Path, inside_run: Callable[[datetime], bool]) -> None:
    stored = 0
    for document in _json_lines(path, "state"):
        observed_at = datetime.fromisoformat(document["observedAt"])
        if not inside_run(observed_at):
            continue
        stored += 1
        service = document.get("service") or {}
        layer = document["layer"]
        items = document.get("items") or []
        key = (run_id, document["nodeName"], layer, observed_at)
        _insert(
            cursor,
            "state_sample",
            "run_id, node, layer, observed_at, monotonic_millis, latency_millis, error_class, "
            "service_namespace, service_name, service_port, version, item_count, truncated",
            [
                (
                    *key,
                    document["monotonicMillis"],
                    document.get("latencyMillis"),
                    document.get("errorClass", ""),
                    service.get("namespace", ""),
                    service.get("name", ""),
                    service.get("port"),
                    document.get("version", ""),
                    len(items),
                    bool(document.get("truncated")),
                )
            ],
        )
        if layer in STATE_ITEMS:
            table, columns, build = STATE_ITEMS[layer]
            _insert(
                cursor,
                table,
                f"run_id, node, layer, observed_at, ordinal, {columns}",
                [(*key, ordinal, *build(item)) for ordinal, item in enumerate(items)],
            )
    logger.info("%s: stored %d state samples", path.name, stored)
