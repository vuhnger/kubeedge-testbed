from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

MGEN_EVENTS = ("SEND", "RECV")

_MGEN_LINE = re.compile(r"^(?P<time>\d{2}:\d{2}:\d{2}\.\d+)\s+(?P<event>[A-Z]+)\s+(?P<fields>.*)$")
_FIELD = re.compile(r"(?P<key>\w+)>(?P<value>\S+)")


class MeasurementError(ValueError):
    pass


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
            observed_at=_parse_timestamp(document["observedAt"]),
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


def _parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _maybe_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None
