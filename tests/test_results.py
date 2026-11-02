from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest
from conftest import write_manifest
from testbed.results import DnsAnswer, EndpointAddress, FaultWindow, ResultsError, read_run

SPOOL = Path(__file__).resolve().parents[1] / "workloads" / "service-probe" / "testdata" / "spool"

SEND = "{} SEND proto>{} flow>1 seq>{} srcPort>51920 dst>10.43.232.8/5001 size>1024\n"
MGEN_LOG = (
    "20:47:59.773925 START Mgen Version 5.1.1\n"
    + SEND.format("20:47:59.774066", "UDP", 0)
    + SEND.format("23:59:59.900000", "UDP", 1)
    + SEND.format("00:00:00.100000", "UDP", 2)
    + "20:48:02.774066 RECV proto>UDP flow>1 seq>0 src>10.42.1.9/51920 dst>10.43.232.8/5001 size>1024\n"
)

NODE_SAMPLE = {
    "nodeName": "edge",
    "observedAt": "2026-08-25T10:00:30Z",
    "cpuBusyJiffies": 1,
    "cpuTotalJiffies": 2,
    "memoryTotalBytes": 3,
    "memoryAvailableBytes": 4,
    "interfaces": [
        {"name": "eth0", "receivedBytes": 10, "receivedDrops": 0, "sentBytes": 20, "sentDrops": 3}
    ],
    "processes": [{"name": "edgecore", "processCount": 2, "memoryBytes": 5, "metric": "pss"}],
}

CYCLE = {
    "repetition": 1,
    "target_node": "exp-edge-2",
    "impaired_at": "2026-08-25T06:28:19+00:00",
    "recovered_at": "2026-08-25T06:28:39+00:00",
    "kind": "partition",
    "recovery_observed": False,
}


def read(directory: Path, **manifest):
    write_manifest(directory, **manifest)
    return read_run(directory)


def test_only_send_and_receive_lines_become_packets_and_midnight_moves_forward(tmp_path: Path) -> None:
    (tmp_path / "edge.sender.log").write_text(MGEN_LOG)

    run = read(tmp_path, started_at="2026-08-25T06:28:07+00:00")

    assert run.protocol == "UDP"
    assert [p.sequence for p in run.sent] == [0, 1, 2]
    assert [p.sequence for p in run.received] == [0]
    assert run.sent[2].sent_at.date() == date(2026, 8, 26), "a wall clock without a date must not go back"


def test_a_small_backwards_clock_step_is_not_midnight(tmp_path: Path) -> None:
    (tmp_path / "edge.sender.log").write_text(
        SEND.format("12:00:10.000000", "UDP", 0) + SEND.format("12:00:08.000000", "UDP", 1)
    )

    run = read(tmp_path, started_at="2026-08-25T06:28:07+00:00")

    assert {p.sent_at.date() for p in run.sent} == {date(2026, 8, 25)}


def test_a_line_without_a_sequence_is_not_a_packet(tmp_path: Path) -> None:
    (tmp_path / "edge.sender.log").write_text("12:00:10.000000 SEND proto>UDP flow>1 size>1024\n")

    assert read(tmp_path).sent == ()


def test_a_run_needs_a_protocol_named_only_when_it_carries_two_and_an_idle_run_has_none(
    tmp_path: Path,
) -> None:
    idle = read(tmp_path)
    (tmp_path / "edge.sender.log").write_text(
        SEND.format("12:00:10.000000", "UDP", 0) + SEND.format("12:00:11.000000", "TCP", 0)
    )

    assert (idle.protocol, idle.sent) == (None, ())
    with pytest.raises(ResultsError, match="\\['TCP', 'UDP'\\]"):
        read_run(tmp_path)


def test_node_samples_carry_interfaces_and_processes_skip_bad_json_and_stay_inside_the_run(
    tmp_path: Path,
) -> None:
    early = {**NODE_SAMPLE, "observedAt": "2026-08-25T09:00:00Z"}
    (tmp_path / "edge.metrics.ndjson").write_text(
        "\n".join([json.dumps(early), json.dumps(NODE_SAMPLE), "not json"])
    )

    run = read(tmp_path, started_at="2026-08-25T10:00:00+00:00", finished_at="2026-08-25T10:01:00+00:00")

    assert len(run.resources) == 1
    assert run.resources[0].storage_total_bytes is None
    interface = run.interfaces[0]
    assert (interface.interface, interface.received_bytes, interface.sent_drops) == ("eth0", 10, 3)
    process = run.processes[0]
    assert (process.process, process.process_count, process.memory_bytes, process.metric) == (
        "edgecore",
        2,
        5,
        "pss",
    )


def test_a_manifest_names_the_run_and_its_windows(tmp_path: Path) -> None:
    named = read(tmp_path, stack="direct", cycles=[CYCLE])

    assert (named.run_id, named.experiment, named.stack) == ("unit", "unit", "direct")
    assert isinstance(named.windows[0], FaultWindow)
    assert named.windows[0][:2] == (1, "exp-edge-2")
    assert named.windows[0].kind == "partition"


def test_a_record_from_before_the_rebuild_still_reads(tmp_path: Path) -> None:
    old = {"plan": "old", "environment": "exp", "experiment": None, "stack": None}
    path = write_manifest(tmp_path, **old, arm="direct")
    path.write_text(path.read_text().replace('"experiment": null, ', "").replace('"stack": null, ', ""))

    assert (read_run(tmp_path).experiment, read_run(tmp_path).stack) == ("old", "direct")


def test_a_directory_without_a_record_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ResultsError, match="not a finished run"):
        read_run(tmp_path)


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("anonymous.log", "does not name the node"),
        ("edge.mystery.ndjson", "role 'mystery', which no reader knows"),
    ],
)
def test_files_that_cannot_be_attributed_are_refused(tmp_path: Path, name: str, message: str) -> None:
    (tmp_path / name).write_text("{}\n")

    with pytest.raises(ResultsError, match=message):
        read(tmp_path)


def test_the_probe_spool_is_read_whole_whatever_the_window(tmp_path: Path) -> None:
    shutil.copyfile(SPOOL / "probe.ndjson", tmp_path / "exp-edge-1.probe.ndjson")

    attempts = read(tmp_path, finished_at="2026-09-07T10:00:00.001+00:00").attempts

    assert len(attempts) == 6
    assert attempts[0].node == "exp-edge-1"
    assert attempts[0].outcome == "success"
    assert attempts[1].outcome == "failure"
    assert attempts[1].responder_ip == ""


def test_convergence_samples_and_their_items_are_read_inside_the_window(tmp_path: Path) -> None:
    shutil.copyfile(SPOOL / "convergence.ndjson", tmp_path / "exp-edge-1.convergence.ndjson")

    states = read(
        tmp_path, started_at="2026-09-07T10:00:00+00:00", finished_at="2026-09-07T10:00:05.021+00:00"
    ).states

    assert [state.layer for state in states] == [
        "dns",
        "endpoints",
        "mesh",
        "conntrack",
        "dns",
        "endpoints",
        "conntrack",
    ]
    assert states[0].dns_answers == (DnsAnswer("10.96.0.5"),)
    assert [a.ready for s in states for a in s.endpoint_addresses] == [True, False, True]
    assert isinstance(states[1].endpoint_addresses[0], EndpointAddress)
    assert len(states[2].mesh_peers) == 3
    assert states[3].conntrack_entries[0].original_source


def test_convergence_samples_after_the_run_are_left_out(tmp_path: Path) -> None:
    shutil.copyfile(SPOOL / "convergence.ndjson", tmp_path / "exp-edge-1.convergence.ndjson")

    run = read(tmp_path, started_at="2026-09-07T10:00:00+00:00", finished_at="2026-09-07T10:00:05.005+00:00")

    assert len(run.states) == 3


def test_a_probe_line_in_a_convergence_spool_is_refused(tmp_path: Path) -> None:
    shutil.copyfile(SPOOL / "probe.ndjson", tmp_path / "exp-edge-1.convergence.ndjson")

    with pytest.raises(ResultsError, match="'probe' line where the reader expects 'state'"):
        read(tmp_path)
