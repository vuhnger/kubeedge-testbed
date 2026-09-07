from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from testbed.arms import DEFAULT_ARM

SCHEDULED_PARTITION = "partition"


@dataclass(frozen=True)
class SentPacket:
    flow: int
    sequence: int
    sent_at: datetime
    size_bytes: int | None = None


@dataclass(frozen=True)
class ReceivedPacket:
    flow: int
    sequence: int
    received_at: datetime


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
    resources: tuple[ResourceSample, ...] = field(default=())
    interfaces: tuple[InterfaceSample, ...] = field(default=())
    processes: tuple[ProcessSample, ...] = field(default=())
    arm: str = DEFAULT_ARM
