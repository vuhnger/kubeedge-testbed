from __future__ import annotations

import json
import re
from collections import namedtuple
from datetime import UTC, datetime, time, timedelta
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
StateSample = namedtuple("StateSample", "node layer observed_at monotonic_millis error items", defaults=((),))
RunObservations = namedtuple(
    "RunObservations",
    "run_id experiment sent received windows resources interfaces processes attempts states stack protocol",
    defaults=((),) * 8 + (DEFAULT_STACK, None),
)

MIDNIGHT_JUMP = timedelta(hours=12)
MGEN_LINE = re.compile(r"^(\d{2}:\d{2}:\d{2}\.\d+)\s+(SEND|RECV)\s+(.*)$")
MGEN_FIELD = re.compile(r"(\w+)>(\S+)")
FILE_NAME = re.compile(r"[^.]+\.([^.]+)\.[^.]+")
KINDS = {"metrics": None, "probe": "probe", "convergence": "state"}


class ResultsError(RuntimeError):
    pass


def read_run(directory: Path) -> RunObservations:
    manifest = directory / "run.json"
    if not manifest.exists():
        raise ResultsError(f"{manifest} is missing, so this directory is not a finished run")
    record = json.loads(manifest.read_text())
    started_at = datetime.fromisoformat(record["started_at"])
    finished_at = datetime.fromisoformat(record["finished_at"]) if record.get("finished_at") else None

    flows = [row for path in sorted(directory.glob("*.log")) for row in _flow_rows(path, started_at.date())]
    protocols = sorted({row[1] for row in flows if row[0] == "SEND" and row[1]})
    if len(protocols) > 1:
        raise ResultsError(f"run '{record['run_id']}' carries {protocols} traffic, which share flow numbers")
    protocol = protocols[0] if protocols else None
    packets = [row for row in flows if row[1] == protocol and row[3] is not None] if protocol else []

    observed = {"resources": [], "processes": [], "interfaces": [], "attempts": [], "states": []}
    for path in sorted(directory.glob("*.ndjson")):
        role = _role(path)
        if role not in KINDS:
            raise ResultsError(f"'{path.name}' has role '{role}', and the known roles are {sorted(KINDS)}")
        for document in _json_lines(path, KINDS[role]):
            if role == "probe":
                observed["attempts"].append(_attempt(document))
                continue
            at = datetime.fromisoformat(document["observedAt"])
            if at >= started_at and (finished_at is None or at <= finished_at):
                _add_sample(document, at, role, observed)

    return RunObservations(
        run_id=record["run_id"],
        experiment=record["experiment"]["name"],
        sent=tuple(SentPacket(*row[1:]) for row in packets if row[0] == "SEND"),
        received=tuple(ReceivedPacket(*row[1:]) for row in packets if row[0] == "RECV"),
        windows=tuple(
            FaultWindow(
                cycle["repetition"],
                cycle["target_node"],
                datetime.fromisoformat(cycle["impaired_at"]),
                datetime.fromisoformat(cycle["recovered_at"]),
                cycle["kind"],
            )
            for cycle in record.get("cycles") or ()
        ),
        stack=record["stack"],
        protocol=protocol,
        **{field: tuple(rows) for field, rows in observed.items()},
    )


def _role(path):
    match = FILE_NAME.fullmatch(path.name)
    if not match:
        raise ResultsError(f"'{path.name}' is not named <node>.<role>.<extension>")
    return match[1]


def _flow_rows(path, run_date):
    _role(path)
    previous = None
    for line in path.read_text(errors="replace").splitlines():
        match = MGEN_LINE.match(line.strip())
        if not match:
            continue
        at = datetime.combine(run_date, time.fromisoformat(match[1]), tzinfo=UTC)
        if previous is not None and previous - at >= MIDNIGHT_JUMP:
            at += timedelta(days=1)
        previous = at
        fields = dict(MGEN_FIELD.findall(match[3]))
        sequence = fields.get("seq", "")
        yield (
            match[2],
            fields.get("proto"),
            int(fields.get("flow", 0)),
            int(sequence) if sequence.isdigit() else None,
            at,
        )


def _json_lines(path, kind):
    for line in path.read_text(errors="replace").splitlines():
        try:
            document = json.loads(line)
        except json.JSONDecodeError:
            continue
        if kind and document.get("kind") != kind:
            raise ResultsError(f"{path.name} holds a '{document.get('kind')}' line, not '{kind}'")
        yield document


def _attempt(document):
    responder = (document.get("response") or {}).get("responder") or {}
    return ProbeAttempt(
        document["nodeName"],
        datetime.fromisoformat(document["sentAt"]),
        document["monotonicMillis"],
        document["outcome"],
        responder.get("podName", ""),
        responder.get("podIP", ""),
    )


def _add_sample(document, at, role, observed):
    node = document["nodeName"]
    if role == "convergence":
        items = tuple(document.get("items") or ())
        state = StateSample(
            node, document["layer"], at, document["monotonicMillis"], document.get("error", ""), items
        )
        observed["states"].append(state)
        return
    storage = document.get("storage") or {}
    has_storage = bool(storage.get("totalBytes"))
    observed["resources"].append(
        ResourceSample(
            node,
            at,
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
            node, at, p["name"], p.get("processCount", 1), p["memoryBytes"], p.get("metric", "unknown")
        )
        for p in document.get("processes") or ()
    ]
    observed["interfaces"] += [
        InterfaceSample(
            node, i["name"], at, i["receivedBytes"], i["receivedDrops"], i["sentBytes"], i["sentDrops"]
        )
        for i in document.get("interfaces") or ()
    ]
