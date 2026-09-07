from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol

from .observations import (
    InterfaceSample,
    PartitionWindow,
    ProcessSample,
    ReceivedPacket,
    ResourceSample,
    RunObservations,
    SentPacket,
)


class Cursor(Protocol):
    def execute(self, query: str, parameters: tuple[object, ...] = ()) -> object: ...

    def fetchall(self) -> list[tuple]: ...


class UnknownRun(LookupError):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"no run called '{run_id}' has been ingested")


class MixedProtocols(ValueError):
    def __init__(self, run_id: str, protocols: Sequence[str]) -> None:
        super().__init__(
            f"run '{run_id}' carries {list(protocols)} traffic and no protocol was named; "
            "UDP and TCP packets share flow and sequence numbers, so analysing them together "
            "would let one protocol's delivery stand in for the other's"
        )


RUN = """
SELECT plan, environment, started_at, arm
FROM experiment_run
WHERE run_id = %s
"""

PROTOCOLS = """
SELECT DISTINCT protocol
FROM flow_sample
WHERE run_id = %s AND event = 'SEND' AND protocol IS NOT NULL
ORDER BY protocol
"""

SENT = """
SELECT protocol, flow, sequence, occurred_at AS sent_at, size_bytes
FROM flow_sample
WHERE run_id = %s AND event = 'SEND' AND sequence IS NOT NULL AND protocol = %s
ORDER BY occurred_at
"""

RECEIVED = """
SELECT protocol, flow, sequence, occurred_at AS received_at
FROM flow_sample
WHERE run_id = %s AND event = 'RECV' AND sequence IS NOT NULL AND protocol = %s
ORDER BY occurred_at
"""

WINDOWS = """
SELECT repetition, target_node, impaired_at, recovered_at, kind, recovery_observed
FROM run_window
WHERE run_id = %s
ORDER BY impaired_at
"""

RESOURCES = """
SELECT node, observed_at, cpu_busy_jiffies, cpu_total_jiffies,
       memory_total_bytes, memory_available_bytes,
       storage_total_bytes, storage_free_bytes
FROM node_sample
WHERE run_id = %s
ORDER BY node, observed_at
"""


PROCESSES = """
SELECT node, observed_at, process, process_count, memory_bytes, metric
FROM process_sample
WHERE run_id = %s
ORDER BY node, process, observed_at
"""


INTERFACES = """
SELECT node, interface, observed_at, received_bytes, received_packets, received_drops,
       sent_bytes, sent_packets, sent_drops
FROM interface_sample
WHERE run_id = %s
ORDER BY node, interface, observed_at
"""


def read_run(cursor: Cursor, run_id: str, protocol: str | None = None) -> RunObservations:
    cursor.execute(RUN, (run_id,))
    described = cursor.fetchall()
    if not described:
        raise UnknownRun(run_id)
    plan, environment, started_at, arm = described[0]

    protocol = protocol or _the_only_protocol_of(cursor, run_id)
    sent, received = _packets_of(cursor, run_id, protocol)

    return RunObservations(
        run_id=run_id,
        plan=plan,
        environment=environment,
        started_at=started_at,
        sent=sent,
        received=received,
        windows=_read(cursor, WINDOWS, (run_id,), PartitionWindow),
        resources=_read(cursor, RESOURCES, (run_id,), ResourceSample),
        interfaces=_read(cursor, INTERFACES, (run_id,), InterfaceSample),
        processes=_read(cursor, PROCESSES, (run_id,), ProcessSample),
        arm=arm,
        protocol=protocol,
    )


def _read[Row](
    cursor: Cursor, query: str, parameters: tuple[object, ...], into: Callable[..., Row]
) -> tuple[Row, ...]:
    cursor.execute(query, parameters)
    return tuple(into(*row) for row in cursor.fetchall())


def _the_only_protocol_of(cursor: Cursor, run_id: str) -> str | None:
    cursor.execute(PROTOCOLS, (run_id,))
    protocols = [protocol for (protocol,) in cursor.fetchall()]
    if len(protocols) > 1:
        raise MixedProtocols(run_id, protocols)
    return protocols[0] if protocols else None


def _packets_of(
    cursor: Cursor, run_id: str, protocol: str | None
) -> tuple[tuple[SentPacket, ...], tuple[ReceivedPacket, ...]]:
    if protocol is None:
        return (), ()
    sent = _read(cursor, SENT, (run_id, protocol), SentPacket)
    received = _read(cursor, RECEIVED, (run_id, protocol), ReceivedPacket)
    return sent, received
