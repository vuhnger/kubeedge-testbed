from __future__ import annotations

import json
import re
from collections import namedtuple
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from .config import DEFAULT_STACK

SentPacket = namedtuple("SentPacket", "protocol flow sequence sent_at")
ReceivedPacket = namedtuple("ReceivedPacket", "protocol flow sequence received_at")
FaultWindow = namedtuple(
    "FaultWindow", "repetition target_node impaired_at recovered_at kind", defaults=("partition",)
)
ProbeAttempt = namedtuple("ProbeAttempt", "node sent_at monotonic_millis outcome responder_pod responder_ip")
ResourceSample = namedtuple(
    "ResourceSample",
    "node observed_at cpu_busy_jiffies cpu_total_jiffies memory_total_bytes memory_available_bytes "
    "storage_total_bytes storage_free_bytes",
    defaults=(None, None),
)
ProcessSample = namedtuple("ProcessSample", "node observed_at process process_count memory_bytes metric")
InterfaceSample = namedtuple(
    "InterfaceSample", "node interface observed_at received_bytes received_drops sent_bytes sent_drops"
)
DnsAnswer = namedtuple("DnsAnswer", "address")
EndpointAddress = namedtuple("EndpointAddress", "address pod ready")
MeshPeer = namedtuple("MeshPeer", "peer direction retransmits")
ConntrackEntry = namedtuple(
    "ConntrackEntry",
    "original_source original_source_port original_destination original_destination_port unreplied",
)
StateSample = namedtuple(
    "StateSample",
    "node layer observed_at monotonic_millis error dns_answers endpoint_addresses mesh_peers "
    "conntrack_entries",
    defaults=((), (), (), ()),
)
RunObservations = namedtuple(
    "RunObservations",
    "run_id experiment sent received windows resources interfaces processes attempts states stack protocol",
    defaults=((),) * 8 + (DEFAULT_STACK, None),
)

PARTS_IN_A_LOG_NAME = 3
MIDNIGHT_JUMP = timedelta(hours=12)
MGEN_LINE = re.compile(r"^(\d{2}:\d{2}:\d{2}\.\d+)\s+(SEND|RECV)\s+(.*)$")
MGEN_FIELD = re.compile(r"(\w+)>(\S+)")


class ResultsError(RuntimeError):
    pass


def read_run(directory: Path) -> RunObservations:
    manifest = directory / "run.json"
    if not manifest.exists():
        raise ResultsError(f"{manifest} is missing, so this directory is not a finished run")
    record = json.loads(manifest.read_text())
    started_at = datetime.fromisoformat(record["started_at"])
    finished_at = datetime.fromisoformat(record["finished_at"]) if record.get("finished_at") else None

    def inside_run(moment: datetime) -> bool:
        return moment >= started_at and (finished_at is None or moment <= finished_at)

    flows = [row for path in sorted(directory.glob("*.log")) for row in _flow_rows(path, started_at.date())]
    protocols = sorted({row[1] for row in flows if row[0] == "SEND" and row[1]})
    if len(protocols) > 1:
        raise ResultsError(
            f"run '{record['run_id']}' carries {protocols} traffic; UDP and TCP packets share flow "
            "and sequence numbers, so analysing them together would let one protocol's delivery "
            "stand in for the other's"
        )
    protocol = protocols[0] if protocols else None
    packets = [row for row in flows if row[1] == protocol and row[3] is not None] if protocol else []

    observed: dict[str, list] = {
        "resources": [],
        "processes": [],
        "interfaces": [],
        "attempts": [],
        "states": [],
    }
    readers = {"metrics": _node_samples, "probe": _probe_samples, "convergence": _state_samples}
    for path in sorted(directory.glob("*.ndjson")):
        role = _role(path)
        if role not in readers:
            raise ResultsError(
                f"'{path.name}' has role '{role}', which no reader knows; the known roles are "
                f"{sorted(readers)}. Skipping it would drop a whole kind of measurement without a word"
            )
        readers[role](path, inside_run, observed)

    return RunObservations(
        run_id=record["run_id"],
        experiment=record["experiment"]["name"] if "experiment" in record else record["plan"],
        sent=tuple(SentPacket(*row[1:]) for row in packets if row[0] == "SEND"),
        received=tuple(ReceivedPacket(*row[1:]) for row in packets if row[0] == "RECV"),
        windows=tuple(
            FaultWindow(
                cycle["repetition"],
                cycle["target_node"],
                datetime.fromisoformat(cycle["impaired_at"]),
                datetime.fromisoformat(cycle["recovered_at"]),
                cycle.get("kind", "partition"),
            )
            for cycle in record.get("cycles") or ()
        ),
        stack=record.get("stack") or record.get("arm") or DEFAULT_STACK,
        protocol=protocol,
        **{field: tuple(rows) for field, rows in observed.items()},
    )


def _role(path: Path) -> str:
    parts = path.name.split(".")
    if len(parts) != PARTS_IN_A_LOG_NAME or not all(parts):
        raise ResultsError(
            f"'{path.name}' does not name the node it came from; the collector writes "
            "<node>.<role>.<extension> so a sample can never be attributed to the wrong node"
        )
    return parts[1]


def _flow_rows(path: Path, run_date: date) -> Iterator[tuple]:
    _role(path)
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
            fields.get("proto"),
            _integer(fields.get("flow", 0)),
            _integer(fields.get("seq")),
            occurred_at,
        )


def _integer(value: str | int | None) -> int | None:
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
            raise ResultsError(
                f"{path.name} holds a '{document.get('kind')}' line where the reader expects '{kind}'; "
                "reading it as the wrong kind would silently mislabel a whole measurement"
            )
        yield document


def _node_samples(path: Path, inside_run: Callable[[datetime], bool], observed: dict[str, list]) -> None:
    for document in _json_lines(path):
        observed_at = datetime.fromisoformat(document["observedAt"])
        if not inside_run(observed_at):
            continue
        node = document["nodeName"]
        storage = document.get("storage") or {}
        has_storage = bool(storage.get("totalBytes"))
        observed["resources"].append(
            ResourceSample(
                node,
                observed_at,
                document["cpuBusyJiffies"],
                document["cpuTotalJiffies"],
                document["memoryTotalBytes"],
                document["memoryAvailableBytes"],
                storage["totalBytes"] if has_storage else None,
                storage.get("freeBytes") if has_storage else None,
            )
        )
        observed["processes"] += [
            ProcessSample(
                node,
                observed_at,
                seen["name"],
                seen.get("processCount", 1),
                seen["memoryBytes"],
                seen.get("metric", "unknown"),
            )
            for seen in document.get("processes") or ()
        ]
        observed["interfaces"] += [
            InterfaceSample(
                node,
                seen["name"],
                observed_at,
                seen["receivedBytes"],
                seen["receivedDrops"],
                seen["sentBytes"],
                seen["sentDrops"],
            )
            for seen in document.get("interfaces") or ()
        ]


def _probe_samples(path: Path, _inside_run: Callable[[datetime], bool], observed: dict[str, list]) -> None:
    for document in _json_lines(path, "probe"):
        responder = (document.get("response") or {}).get("responder") or {}
        observed["attempts"].append(
            ProbeAttempt(
                document["nodeName"],
                datetime.fromisoformat(document["sentAt"]),
                document["monotonicMillis"],
                document["outcome"],
                responder.get("podName", ""),
                responder.get("podIP", ""),
            )
        )


def _original_flow(item: dict) -> tuple:
    side = item.get("original") or {}
    return (
        side.get("source", ""),
        side.get("sourcePort"),
        side.get("destination", ""),
        side.get("destinationPort"),
    )


STATE_ITEMS = {
    "dns": ("dns_answers", DnsAnswer, lambda item: (item.get("address", ""),)),
    "endpoints": (
        "endpoint_addresses",
        EndpointAddress,
        lambda item: (item.get("address", ""), item.get("pod", ""), bool(item.get("ready"))),
    ),
    "mesh": (
        "mesh_peers",
        MeshPeer,
        lambda item: (item.get("peer", ""), item.get("direction", ""), item.get("retransmits")),
    ),
    "conntrack": (
        "conntrack_entries",
        ConntrackEntry,
        lambda item: (*_original_flow(item), bool(item.get("unreplied"))),
    ),
}


def _state_samples(path: Path, inside_run: Callable[[datetime], bool], observed: dict[str, list]) -> None:
    for document in _json_lines(path, "state"):
        observed_at = datetime.fromisoformat(document["observedAt"])
        if not inside_run(observed_at):
            continue
        layer = document["layer"]
        children = {}
        if layer in STATE_ITEMS:
            field, into, build = STATE_ITEMS[layer]
            children[field] = tuple(into(*build(item)) for item in document.get("items") or ())
        observed["states"].append(
            StateSample(
                document["nodeName"],
                layer,
                observed_at,
                document["monotonicMillis"],
                document.get("error", ""),
                **children,
            )
        )
