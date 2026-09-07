from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

PROBE_KIND = "probe"
STATE_KIND = "state"
MGEN_EVENTS = ("SEND", "RECV")


class MeasurementError(RuntimeError):
    pass


_MGEN_LINE = re.compile(r"^(?P<time>\d{2}:\d{2}:\d{2}\.\d+)\s+(?P<event>[A-Z]+)\s+(?P<fields>.*)$")
_FIELD = re.compile(r"(?P<key>\w+)>(?P<value>\S+)")


@dataclass(frozen=True)
class FlowSample:
    node: str
    event: str
    flow: int
    sequence: int | None
    occurred_at: datetime
    size_bytes: int | None
    protocol: str | None
    destination: str | None


@dataclass(frozen=True)
class NodeSample:
    node: str
    observed_at: datetime
    cpu_busy_jiffies: int
    cpu_total_jiffies: int
    memory_total_bytes: int
    memory_available_bytes: int
    interfaces: tuple[dict[str, int | str], ...]
    processes: tuple[dict[str, int | str], ...] = ()
    storage_path: str | None = None
    storage_total_bytes: int | None = None
    storage_free_bytes: int | None = None


def read_flow_samples(path: Path, node: str, run_date: date) -> Iterator[FlowSample]:
    previous: datetime | None = None
    for line in path.read_text(errors="replace").splitlines():
        match = _MGEN_LINE.match(line.strip())
        if not match or match["event"] not in MGEN_EVENTS:
            continue

        occurred_at = _stamp(match["time"], run_date, previous)
        previous = occurred_at
        fields = {found["key"]: found["value"] for found in _FIELD.finditer(match["fields"])}

        yield FlowSample(
            node=node,
            event=match["event"],
            flow=int(fields.get("flow", 0)),
            sequence=_maybe_int(fields.get("seq")),
            occurred_at=occurred_at,
            size_bytes=_maybe_int(fields.get("size")),
            protocol=fields.get("proto"),
            destination=fields.get("dst"),
        )


def read_node_samples(path: Path) -> Iterator[NodeSample]:
    for line in path.read_text(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            document = json.loads(line)
        except json.JSONDecodeError:
            continue

        yield NodeSample(
            node=document["nodeName"],
            observed_at=datetime.fromisoformat(document["observedAt"]),
            cpu_busy_jiffies=document["cpuBusyJiffies"],
            cpu_total_jiffies=document["cpuTotalJiffies"],
            memory_total_bytes=document["memoryTotalBytes"],
            memory_available_bytes=document["memoryAvailableBytes"],
            interfaces=tuple(document.get("interfaces") or ()),
            processes=tuple(document.get("processes") or ()),
            **_storage_of(document),
        )


def _storage_of(document: dict) -> dict[str, object]:
    storage = document.get("storage")
    if not storage or not storage.get("totalBytes"):
        return {}
    return {
        "storage_path": storage.get("path"),
        "storage_total_bytes": storage["totalBytes"],
        "storage_free_bytes": storage.get("freeBytes"),
    }


SMALLEST_BACKWARDS_JUMP_THAT_IS_MIDNIGHT = timedelta(hours=12)


def _stamp(clock: str, run_date: date, previous: datetime | None) -> datetime:
    parsed = time.fromisoformat(clock)
    stamped = datetime.combine(run_date, parsed, tzinfo=UTC)
    if previous is not None and previous - stamped >= SMALLEST_BACKWARDS_JUMP_THAT_IS_MIDNIGHT:
        stamped += timedelta(days=1)
    return stamped


def _maybe_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


@dataclass(frozen=True)
class ProbeSample:
    node: str
    sequence: int
    sent_at: datetime
    monotonic_millis: int
    transport: str
    target_name: str
    target_port: int | None
    dns_server: str
    dns_addresses: tuple[str, ...]
    dns_latency_millis: float | None
    dns_error_class: str
    connect_address: str
    connect_latency_millis: float | None
    connect_error_class: str
    response_latency_millis: float | None
    response_error_class: str
    responder_pod: str
    responder_ip: str
    responder_node: str
    total_latency_millis: float | None
    outcome: str
    failed_phase: str


@dataclass(frozen=True)
class DnsAnswer:
    address: str


@dataclass(frozen=True)
class EndpointAddress:
    address: str
    pod: str
    endpoint_node: str
    ready: bool


@dataclass(frozen=True)
class MeshPeer:
    peer: str
    peer_port: int | None
    direction: str
    tx_queue_bytes: int | None
    rx_queue_bytes: int | None
    retransmits: int | None


@dataclass(frozen=True)
class ConntrackEntry:
    protocol: str
    state: str
    timeout_seconds: int | None
    original_source: str
    original_source_port: int | None
    original_destination: str
    original_destination_port: int | None
    reply_source: str
    reply_source_port: int | None
    reply_destination: str
    reply_destination_port: int | None
    unreplied: bool
    assured: bool


StateItem = DnsAnswer | EndpointAddress | MeshPeer | ConntrackEntry


@dataclass(frozen=True)
class StateSample:
    node: str
    layer: str
    observed_at: datetime
    monotonic_millis: int
    latency_millis: float | None
    error_class: str
    environment: str
    service_namespace: str
    service_name: str
    service_port: int | None
    version: str
    item_count: int
    truncated: bool
    items: tuple[StateItem, ...]


def read_probe_samples(path: Path) -> Iterator[ProbeSample]:
    for document in _json_lines_of_kind(path, PROBE_KIND):
        target = document.get("target") or {}
        dns = document.get("dns") or {}
        connect = document.get("connect") or {}
        response = document.get("response") or {}
        responder = response.get("responder") or {}
        yield ProbeSample(
            node=document["nodeName"],
            sequence=document["sequence"],
            sent_at=datetime.fromisoformat(document["sentAt"]),
            monotonic_millis=document["monotonicMillis"],
            transport=document["transport"],
            target_name=target.get("name", ""),
            target_port=target.get("port"),
            dns_server=target.get("dnsServer", ""),
            dns_addresses=tuple(dns.get("addresses") or ()),
            dns_latency_millis=dns.get("latencyMillis"),
            dns_error_class=dns.get("errorClass", ""),
            connect_address=connect.get("address", ""),
            connect_latency_millis=connect.get("latencyMillis"),
            connect_error_class=connect.get("errorClass", ""),
            response_latency_millis=response.get("latencyMillis"),
            response_error_class=response.get("errorClass", ""),
            responder_pod=responder.get("podName", ""),
            responder_ip=responder.get("podIP", ""),
            responder_node=responder.get("nodeName", ""),
            total_latency_millis=document.get("totalLatencyMillis"),
            outcome=document["outcome"],
            failed_phase=document.get("failedPhase", ""),
        )


def read_state_samples(path: Path) -> Iterator[StateSample]:
    for document in _json_lines_of_kind(path, STATE_KIND):
        service = document.get("service") or {}
        layer = document["layer"]
        raw_items = document.get("items") or []
        yield StateSample(
            node=document["nodeName"],
            layer=layer,
            observed_at=datetime.fromisoformat(document["observedAt"]),
            monotonic_millis=document["monotonicMillis"],
            latency_millis=document.get("latencyMillis"),
            error_class=document.get("errorClass", ""),
            environment=document.get("environment", ""),
            service_namespace=service.get("namespace", ""),
            service_name=service.get("name", ""),
            service_port=service.get("port"),
            version=document.get("version", ""),
            item_count=len(raw_items),
            truncated=bool(document.get("truncated", False)),
            items=_state_items(layer, raw_items),
        )


def _json_lines_of_kind(path: Path, expected_kind: str) -> Iterator[dict]:
    for line in path.read_text(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            document = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = document.get("kind")
        if kind != expected_kind:
            raise MeasurementError(
                f"{path.name} holds a '{kind}' line where the reader expects '{expected_kind}'; "
                "storing it under the wrong table would silently mislabel a whole measurement"
            )
        yield document


def _state_items(layer: str, raw_items: list[dict]) -> tuple[StateItem, ...]:
    builder = _ITEM_BUILDER_BY_LAYER.get(layer)
    if builder is None:
        return ()
    return tuple(builder(item) for item in raw_items)


def _dns_answer(item: dict) -> DnsAnswer:
    return DnsAnswer(address=item.get("address", ""))


def _endpoint_address(item: dict) -> EndpointAddress:
    return EndpointAddress(
        address=item.get("address", ""),
        pod=item.get("pod", ""),
        endpoint_node=item.get("endpointNode", ""),
        ready=bool(item.get("ready", False)),
    )


def _mesh_peer(item: dict) -> MeshPeer:
    return MeshPeer(
        peer=item.get("peer", ""),
        peer_port=item.get("peerPort"),
        direction=item.get("direction", ""),
        tx_queue_bytes=item.get("txQueueBytes"),
        rx_queue_bytes=item.get("rxQueueBytes"),
        retransmits=item.get("retransmits"),
    )


def _conntrack_entry(item: dict) -> ConntrackEntry:
    original = item.get("original") or {}
    reply = item.get("reply") or {}
    return ConntrackEntry(
        protocol=item.get("protocol", ""),
        state=item.get("state", ""),
        timeout_seconds=item.get("timeoutSeconds"),
        original_source=original.get("source", ""),
        original_source_port=original.get("sourcePort"),
        original_destination=original.get("destination", ""),
        original_destination_port=original.get("destinationPort"),
        reply_source=reply.get("source", ""),
        reply_source_port=reply.get("sourcePort"),
        reply_destination=reply.get("destination", ""),
        reply_destination_port=reply.get("destinationPort"),
        unreplied=bool(item.get("unreplied", False)),
        assured=bool(item.get("assured", False)),
    )


_ITEM_BUILDER_BY_LAYER = {
    "dns": _dns_answer,
    "endpoints": _endpoint_address,
    "mesh": _mesh_peer,
    "conntrack": _conntrack_entry,
}
