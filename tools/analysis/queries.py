from __future__ import annotations

from collections import defaultdict

from .observations import (
    ConntrackEntry,
    DnsAnswer,
    EndpointAddress,
    InterfaceSample,
    MeshPeer,
    PartitionWindow,
    ProbeAttempt,
    ProcessSample,
    ReceivedPacket,
    ResourceSample,
    RunObservations,
    SentPacket,
    StateSample,
)


class UnknownRun(LookupError):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"no run called '{run_id}' has been ingested")


class MixedProtocols(ValueError):
    def __init__(self, run_id: str, protocols: list[str]) -> None:
        super().__init__(
            f"run '{run_id}' carries {protocols} traffic and no protocol was named; "
            "UDP and TCP packets share flow and sequence numbers, so analysing them together "
            "would let one protocol's delivery stand in for the other's"
        )


RUN = "SELECT plan, environment, started_at, arm FROM experiment_run WHERE run_id = %s"

PROTOCOLS = """
SELECT DISTINCT protocol FROM flow_sample
WHERE run_id = %s AND event = 'SEND' AND protocol IS NOT NULL
ORDER BY protocol
"""

PACKETS = """
SELECT protocol, flow, sequence, occurred_at FROM flow_sample
WHERE run_id = %s AND event = %s AND sequence IS NOT NULL AND protocol = %s
ORDER BY occurred_at
"""

STATE_ITEMS = (
    ("dns_answers", DnsAnswer, "dns_answer"),
    ("endpoint_addresses", EndpointAddress, "endpoint_address"),
    ("mesh_peers", MeshPeer, "mesh_peer"),
    ("conntrack_entries", ConntrackEntry, "conntrack_entry"),
)

CHILD_FIELDS = {field for field, _, _ in STATE_ITEMS}


def _read(cursor, into, table, order, run_id):
    columns = ", ".join(field for field in into._fields if field not in CHILD_FIELDS)
    cursor.execute(f"SELECT {columns} FROM {table} WHERE run_id = %s ORDER BY {order}", (run_id,))
    return tuple(into(*row) for row in cursor.fetchall())


def read_run(cursor, run_id: str, protocol: str | None = None) -> RunObservations:
    cursor.execute(RUN, (run_id,))
    described = cursor.fetchall()
    if not described:
        raise UnknownRun(run_id)
    plan, environment, started_at, arm = described[0]

    if not protocol:
        cursor.execute(PROTOCOLS, (run_id,))
        protocols = [name for (name,) in cursor.fetchall()]
        if len(protocols) > 1:
            raise MixedProtocols(run_id, protocols)
        protocol = protocols[0] if protocols else None

    packets = []
    for event, into in (("SEND", SentPacket), ("RECV", ReceivedPacket)):
        if protocol:
            cursor.execute(PACKETS, (run_id, event, protocol))
        packets.append(tuple(into(*row) for row in cursor.fetchall()) if protocol else ())

    items = {field: defaultdict(list) for field, _, _ in STATE_ITEMS}
    for field, into, table in STATE_ITEMS:
        for item in _read(cursor, into, table, "node, observed_at, ordinal", run_id):
            items[field][item.node, item.observed_at].append(item)
    states = tuple(
        state._replace(**{field: tuple(items[field][state.node, state.observed_at]) for field in items})
        for state in _read(cursor, StateSample, "state_sample", "node, observed_at", run_id)
    )

    return RunObservations(
        run_id=run_id,
        plan=plan,
        environment=environment,
        started_at=started_at,
        sent=packets[0],
        received=packets[1],
        windows=_read(cursor, PartitionWindow, "run_window", "impaired_at", run_id),
        resources=_read(cursor, ResourceSample, "node_sample", "node, observed_at", run_id),
        interfaces=_read(cursor, InterfaceSample, "interface_sample", "node, interface, observed_at", run_id),
        processes=_read(cursor, ProcessSample, "process_sample", "node, process, observed_at", run_id),
        attempts=_read(cursor, ProbeAttempt, "probe_sample", "node, sent_at", run_id),
        states=states,
        arm=arm,
        protocol=protocol,
    )
