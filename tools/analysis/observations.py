from __future__ import annotations

from collections import namedtuple

from testbed.arms import DEFAULT_ARM

SentPacket = namedtuple("SentPacket", "protocol flow sequence sent_at")
ReceivedPacket = namedtuple("ReceivedPacket", "protocol flow sequence received_at")
PartitionWindow = namedtuple("PartitionWindow", "repetition target_node impaired_at recovered_at")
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
DnsAnswer = namedtuple("DnsAnswer", "node observed_at address")
EndpointAddress = namedtuple("EndpointAddress", "node observed_at address pod ready")
MeshPeer = namedtuple("MeshPeer", "node observed_at peer direction retransmits")
ConntrackEntry = namedtuple(
    "ConntrackEntry",
    "node observed_at original_source original_source_port original_destination "
    "original_destination_port unreplied",
)
StateSample = namedtuple(
    "StateSample",
    "node layer observed_at monotonic_millis error_class dns_answers endpoint_addresses mesh_peers "
    "conntrack_entries",
    defaults=((), (), (), ()),
)
RunObservations = namedtuple(
    "RunObservations",
    "run_id plan environment started_at sent received windows resources interfaces processes attempts "
    "states arm protocol",
    defaults=((),) * 8 + (DEFAULT_ARM, None),
)
