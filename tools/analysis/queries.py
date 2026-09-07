from __future__ import annotations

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


RUN = """
SELECT plan, environment, started_at, arm
FROM experiment_run
WHERE run_id = %s
"""

SENT = """
SELECT flow, sequence, occurred_at, size_bytes
FROM flow_sample
WHERE run_id = %s AND event = 'SEND' AND sequence IS NOT NULL
ORDER BY occurred_at
"""

RECEIVED = """
SELECT flow, sequence, occurred_at
FROM flow_sample
WHERE run_id = %s AND event = 'RECV' AND sequence IS NOT NULL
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


def read_run(cursor: Cursor, run_id: str) -> RunObservations:
    cursor.execute(RUN, (run_id,))
    described = cursor.fetchall()
    if not described:
        raise UnknownRun(run_id)
    plan, environment, started_at, arm = described[0]

    cursor.execute(SENT, (run_id,))
    sent = tuple(
        SentPacket(flow=flow, sequence=sequence, sent_at=occurred_at, size_bytes=size_bytes)
        for flow, sequence, occurred_at, size_bytes in cursor.fetchall()
    )

    cursor.execute(RECEIVED, (run_id,))
    received = tuple(
        ReceivedPacket(flow=flow, sequence=sequence, received_at=occurred_at)
        for flow, sequence, occurred_at in cursor.fetchall()
    )

    cursor.execute(WINDOWS, (run_id,))
    windows = tuple(
        PartitionWindow(
            repetition=repetition,
            target_node=target_node,
            impaired_at=impaired_at,
            recovered_at=recovered_at,
            kind=kind,
            recovery_observed=recovery_observed,
        )
        for (
            repetition,
            target_node,
            impaired_at,
            recovered_at,
            kind,
            recovery_observed,
        ) in cursor.fetchall()
    )

    cursor.execute(RESOURCES, (run_id,))
    resources = tuple(
        ResourceSample(
            node=node,
            observed_at=observed_at,
            cpu_busy_jiffies=cpu_busy_jiffies,
            cpu_total_jiffies=cpu_total_jiffies,
            memory_total_bytes=memory_total_bytes,
            memory_available_bytes=memory_available_bytes,
            storage_total_bytes=storage_total_bytes,
            storage_free_bytes=storage_free_bytes,
        )
        for (
            node,
            observed_at,
            cpu_busy_jiffies,
            cpu_total_jiffies,
            memory_total_bytes,
            memory_available_bytes,
            storage_total_bytes,
            storage_free_bytes,
        ) in cursor.fetchall()
    )

    cursor.execute(INTERFACES, (run_id,))
    interfaces = tuple(
        InterfaceSample(
            node=node,
            interface=interface,
            observed_at=observed_at,
            received_bytes=received_bytes,
            received_packets=received_packets,
            received_drops=received_drops,
            sent_bytes=sent_bytes,
            sent_packets=sent_packets,
            sent_drops=sent_drops,
        )
        for (
            node,
            interface,
            observed_at,
            received_bytes,
            received_packets,
            received_drops,
            sent_bytes,
            sent_packets,
            sent_drops,
        ) in cursor.fetchall()
    )

    cursor.execute(PROCESSES, (run_id,))
    processes = tuple(
        ProcessSample(
            node=node,
            observed_at=observed_at,
            process=process,
            process_count=process_count,
            memory_bytes=memory_bytes,
            metric=metric,
        )
        for node, observed_at, process, process_count, memory_bytes, metric in cursor.fetchall()
    )

    return RunObservations(
        run_id=run_id,
        plan=plan,
        environment=environment,
        started_at=started_at,
        sent=sent,
        received=received,
        windows=windows,
        resources=resources,
        interfaces=interfaces,
        processes=processes,
        arm=arm,
    )
