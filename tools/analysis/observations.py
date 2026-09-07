from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from testbed.arms import DEFAULT_ARM

SCHEDULED_PARTITION = "partition"


PacketKey = tuple[str, int, int]


@dataclass(frozen=True)
class SentPacket:
    protocol: str
    flow: int
    sequence: int
    sent_at: datetime
    size_bytes: int | None = None

    @property
    def key(self) -> PacketKey:
        return (self.protocol, self.flow, self.sequence)


@dataclass(frozen=True)
class ReceivedPacket:
    protocol: str
    flow: int
    sequence: int
    received_at: datetime

    @property
    def key(self) -> PacketKey:
        return (self.protocol, self.flow, self.sequence)


@dataclass(frozen=True)
class PartitionWindow:
    repetition: int
    target_node: str
    impaired_at: datetime
    recovered_at: datetime
    kind: str = SCHEDULED_PARTITION
    recovery_observed: bool = False

    @property
    def injected_seconds(self) -> float:
        return (self.recovered_at - self.impaired_at).total_seconds()


@dataclass(frozen=True)
class Responder:
    pod: str | None
    ip: str | None
    node: str | None


@dataclass(frozen=True)
class ProbeAttempt:
    node: str
    sequence: int
    sent_at: datetime
    monotonic_millis: int
    transport: str
    outcome: str | None
    failed_phase: str | None
    responder: Responder


@dataclass(frozen=True)
class DnsAnswer:
    address: str | None


@dataclass(frozen=True)
class EndpointAddress:
    address: str | None
    pod: str | None
    endpoint_node: str | None
    ready: bool | None


@dataclass(frozen=True)
class MeshPeer:
    peer: str | None
    direction: str | None
    retransmits: int | None


@dataclass(frozen=True)
class ConntrackEntry:
    original_source: str | None
    original_source_port: int | None
    original_destination: str | None
    original_destination_port: int | None
    unreplied: bool | None


@dataclass(frozen=True)
class StateSample:
    node: str
    layer: str
    observed_at: datetime
    monotonic_millis: int
    error_class: str | None
    dns_answers: tuple[DnsAnswer, ...] = ()
    endpoint_addresses: tuple[EndpointAddress, ...] = ()
    mesh_peers: tuple[MeshPeer, ...] = ()
    conntrack_entries: tuple[ConntrackEntry, ...] = ()


@dataclass(frozen=True)
class ResourceSample:
    node: str
    observed_at: datetime
    cpu_busy_jiffies: int
    cpu_total_jiffies: int
    memory_total_bytes: int
    memory_available_bytes: int
    storage_total_bytes: int | None = None
    storage_free_bytes: int | None = None


@dataclass(frozen=True)
class ProcessSample:
    node: str
    observed_at: datetime
    process: str
    process_count: int
    memory_bytes: int
    metric: str


@dataclass(frozen=True)
class InterfaceSample:
    node: str
    interface: str
    observed_at: datetime
    received_bytes: int
    received_packets: int
    received_drops: int
    sent_bytes: int
    sent_packets: int
    sent_drops: int


@dataclass(frozen=True)
class RunObservations:
    run_id: str
    plan: str
    environment: str
    started_at: datetime
    sent: tuple[SentPacket, ...] = ()
    received: tuple[ReceivedPacket, ...] = ()
    windows: tuple[PartitionWindow, ...] = ()
    resources: tuple[ResourceSample, ...] = ()
    interfaces: tuple[InterfaceSample, ...] = ()
    processes: tuple[ProcessSample, ...] = ()
    attempts: tuple[ProbeAttempt, ...] = ()
    states: tuple[StateSample, ...] = ()
    arm: str = DEFAULT_ARM
    protocol: str | None = None
