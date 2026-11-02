from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest
from testbed.results import ResultsError, read_run

SPOOL = Path(__file__).resolve().parents[1] / "workloads" / "service-probe" / "testdata" / "spool"
SEND = "{} SEND proto>{} flow>1 seq>{} srcPort>51920 dst>10.43.232.8/5001 size>1024\n"
RECV = "20:48:02.774066 RECV proto>UDP flow>1 seq>0 src>10.42.1.9/51920 dst>10.43.232.8/5001 size>1024\n"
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
}
MANIFEST = {
    "run_id": "unit",
    "experiment": {"name": "unit"},
    "stack": "edgemesh",
    "started_at": "2026-08-25T06:28:07+00:00",
    "finished_at": "2026-08-25T06:29:07+00:00",
    "cycles": [],
}
STARTED = {"started_at": "2026-09-07T10:00:00+00:00"}


def read(directory: Path, **manifest):
    (directory / "run.json").write_text(json.dumps({**MANIFEST, **manifest}))
    return read_run(directory)


def test_only_send_and_receive_lines_become_packets_and_midnight_moves_forward(tmp_path: Path) -> None:
    log = SEND.format("20:47:59.774066", "UDP", 0) + SEND.format("23:59:59.900000", "UDP", 1)
    log += SEND.format("00:00:00.100000", "UDP", 2) + "20:47:59.773925 START Mgen\n" + RECV
    log += "12:00:10.000000 SEND proto>UDP flow>1 size>1024\n"
    (tmp_path / "edge.sender.log").write_text(log)

    run = read(tmp_path)

    assert run.protocol == "UDP"
    assert [p.sequence for p in run.sent] == [0, 1, 2]
    assert [p.sequence for p in run.received] == [0]
    assert run.sent[2].sent_at.date() == date(2026, 8, 26), "a wall clock without a date must not go back"


def test_a_small_backwards_clock_step_is_not_midnight(tmp_path: Path) -> None:
    log = SEND.format("12:00:10.0", "UDP", 0) + SEND.format("12:00:08.0", "UDP", 1)
    (tmp_path / "edge.sender.log").write_text(log)

    assert {p.sent_at.date() for p in read(tmp_path).sent} == {date(2026, 8, 25)}


def test_a_run_needs_a_protocol_named_only_when_it_carries_two_and_an_idle_run_has_none(
    tmp_path: Path,
) -> None:
    idle = read(tmp_path)
    (tmp_path / "edge.sender.log").write_text(
        SEND.format("12:00:10.0", "UDP", 0) + SEND.format("12:00:11.0", "TCP", 0)
    )

    assert (idle.protocol, idle.sent) == (None, ())
    with pytest.raises(ResultsError, match="\\['TCP', 'UDP'\\]"):
        read_run(tmp_path)


def test_node_samples_carry_interfaces_and_processes_skip_bad_json_and_stay_inside_the_run(
    tmp_path: Path,
) -> None:
    early = {**NODE_SAMPLE, "observedAt": "2026-08-25T09:00:00Z"}
    lines = [json.dumps(early), json.dumps(NODE_SAMPLE), "not json"]
    (tmp_path / "edge.metrics.ndjson").write_text("\n".join(lines))

    run = read(tmp_path, started_at="2026-08-25T10:00:00+00:00", finished_at="2026-08-25T10:01:00+00:00")

    assert len(run.resources) == 1
    assert run.resources[0].storage_total_bytes is None
    interface = run.interfaces[0]
    assert (interface.interface, interface.received_bytes, interface.sent_drops) == ("eth0", 10, 3)
    assert tuple(run.processes[0])[2:] == ("edgecore", 2, 5, "pss")


def test_a_record_names_the_run_its_stack_and_its_windows(tmp_path) -> None:
    run = read(tmp_path, stack="direct", cycles=[CYCLE])

    assert (run.experiment, run.stack) == ("unit", "direct")
    assert [(w.target_node, w.kind) for w in run.windows] == [("exp-edge-2", "partition")]


@pytest.mark.parametrize(
    ("name", "message"),
    [("anonymous.log", "not named"), ("edge.mystery.ndjson", "role 'mystery'"), ("run.json", "is missing")],
)
def test_files_that_cannot_be_attributed_and_a_directory_without_a_record_are_refused(
    tmp_path, name, message
) -> None:
    if name != "run.json":
        (tmp_path / name).write_text("{}\n")
        (tmp_path / "run.json").write_text(json.dumps(MANIFEST))

    with pytest.raises(ResultsError, match=message):
        read_run(tmp_path)


def test_probe_and_convergence_spools_are_read_and_a_probe_line_in_the_wrong_spool_is_refused(
    tmp_path: Path,
) -> None:
    for role in ("probe", "convergence"):
        shutil.copyfile(SPOOL / f"{role}.ndjson", tmp_path / f"exp-edge-1.{role}.ndjson")

    run = read(tmp_path, **STARTED, finished_at="2026-09-07T10:00:05.021+00:00")

    assert (len(run.attempts), run.attempts[1].outcome, run.attempts[1].responder_ip) == (6, "failure", "")
    assert [s.layer for s in run.states] == [
        "dns",
        "endpoints",
        "mesh",
        "conntrack",
        "dns",
        "endpoints",
        "conntrack",
    ]
    assert len(read(tmp_path, **STARTED, finished_at="2026-09-07T10:00:05.005+00:00").states) == 3
    shutil.copyfile(SPOOL / "probe.ndjson", tmp_path / "exp-edge-1.convergence.ndjson")
    with pytest.raises(ResultsError, match="'probe' line, not 'state'"):
        read_run(tmp_path)
