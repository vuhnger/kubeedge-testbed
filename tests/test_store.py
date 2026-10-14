from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest
from conftest import RecordingCursor, write_manifest
from orchestrator.store import StoreError, apply_schema, store_run

ROOT = Path(__file__).resolve().parents[1]
SPOOL = ROOT / "workloads" / "service-probe" / "testdata" / "spool"

SEND = "{} SEND proto>UDP flow>1 seq>{} srcPort>51920 dst>10.43.232.8/5001 size>1024\n"
MGEN_LOG = (
    "20:47:59.773925 START Mgen Version 5.1.1\n"
    + SEND.format("20:47:59.774066", 0)
    + SEND.format("23:59:59.900000", 1)
    + SEND.format("00:00:00.100000", 2)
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
        {
            "name": "eth0",
            "receivedBytes": 10,
            "receivedPackets": 1,
            "receivedDrops": 0,
            "sentBytes": 20,
            "sentPackets": 2,
            "sentDrops": 3,
        }
    ],
}

CYCLE = {
    "repetition": 1,
    "target_node": "staging-edge-2",
    "impaired_at": "2026-08-25T06:28:19+00:00",
    "recovered_at": "2026-08-25T06:28:39+00:00",
    "kind": "partition",
    "recovery_observed": False,
}


def rows(cursor: RecordingCursor, table: str) -> list[tuple]:
    return [row for statement, row in cursor.rows if f"INSERT INTO {table} " in statement]


def store(directory: Path, **manifest) -> RecordingCursor:
    write_manifest(directory, **manifest)
    cursor = RecordingCursor()
    store_run(cursor, directory)
    return cursor


def test_only_send_and_receive_lines_become_flow_samples_and_midnight_moves_forward(tmp_path: Path) -> None:
    (tmp_path / "edge.sender.log").write_text(MGEN_LOG)

    flows = rows(store(tmp_path, started_at="2026-08-25T06:28:07+00:00"), "flow_sample")

    assert [row[2] for row in flows] == ["SEND", "SEND", "SEND", "RECV"]
    assert flows[0][1:5] == ("edge", "SEND", 1, 0)
    assert flows[0][6:9] == (1024, "UDP", "10.43.232.8/5001")
    assert flows[2][5].date() == date(2026, 8, 26), "a wall clock without a date must not travel back in time"


def test_a_small_backwards_clock_step_is_not_midnight(tmp_path: Path) -> None:
    (tmp_path / "edge.sender.log").write_text(
        SEND.format("12:00:10.000000", 0) + SEND.format("12:00:08.000000", 1)
    )

    flows = rows(store(tmp_path, started_at="2026-08-25T06:28:07+00:00"), "flow_sample")

    assert {row[5].date() for row in flows} == {date(2026, 8, 25)}


def test_node_samples_carry_interfaces_skip_bad_json_and_stay_inside_the_run(tmp_path: Path) -> None:
    early = {**NODE_SAMPLE, "observedAt": "2026-08-25T09:00:00Z"}
    (tmp_path / "edge.metrics.ndjson").write_text(
        "\n".join([json.dumps(early), json.dumps(NODE_SAMPLE), "not json"])
    )

    cursor = store(tmp_path, started_at="2026-08-25T10:00:00+00:00", finished_at="2026-08-25T10:01:00+00:00")

    assert len(rows(cursor, "node_sample")) == 1
    assert rows(cursor, "interface_sample")[0][3:] == ("eth0", 10, 1, 0, 20, 2, 3)


def test_a_manifest_with_an_arm_and_window_is_stored(tmp_path: Path) -> None:
    cursor = store(
        tmp_path,
        environment="exp",
        arm="direct",
        protocol="TCP",
        cycles=[{**CYCLE, "kind": "pod-churn", "recovery_observed": True}],
    )

    assert cursor.rows[0][0].startswith("DELETE FROM experiment_run")
    assert rows(cursor, "experiment_run")[0][5:8] == ("direct", "mgen", "TCP")
    assert rows(cursor, "run_window")[0][5:] == ("pod-churn", True)


def test_a_directory_without_a_record_is_refused(tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="not a finished run"):
        store_run(RecordingCursor(), tmp_path)


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("anonymous.log", "does not name the node"),
        ("edge.mystery.ndjson", "role 'mystery', which no reader knows"),
    ],
)
def test_files_that_cannot_be_attributed_are_refused(tmp_path: Path, name: str, message: str) -> None:
    write_manifest(tmp_path)
    (tmp_path / name).write_text("{}\n")

    with pytest.raises(StoreError, match=message):
        store_run(RecordingCursor(), tmp_path)


def test_the_probe_spool_is_stored_whole_whatever_the_window(tmp_path: Path) -> None:
    shutil.copyfile(SPOOL / "probe.ndjson", tmp_path / "exp-edge-1.probe.ndjson")

    probes = rows(store(tmp_path, finished_at="2026-09-07T10:00:00.001+00:00"), "probe_sample")

    assert [row[2] for row in probes] == [1, 2, 3, 4, 5, 6]
    assert probes[0][1] == "exp-edge-1"
    assert probes[0][9] == ["10.96.0.5"]
    assert probes[1][21:] == ("failure", "connect")
    assert (probes[2][9], probes[2][11]) == ([], "timeout")


def test_convergence_samples_and_their_items_are_stored_inside_the_window(tmp_path: Path) -> None:
    shutil.copyfile(SPOOL / "convergence.ndjson", tmp_path / "exp-edge-1.convergence.ndjson")

    cursor = store(
        tmp_path, started_at="2026-09-07T10:00:00+00:00", finished_at="2026-09-07T10:00:05.021+00:00"
    )

    assert [row[2] for row in rows(cursor, "state_sample")] == [
        "dns",
        "endpoints",
        "mesh",
        "conntrack",
        "dns",
        "endpoints",
        "conntrack",
    ]
    assert rows(cursor, "dns_answer")[0][4:] == (0, "10.96.0.5")
    assert [row[8] for row in rows(cursor, "endpoint_address")] == [True, False, True]
    assert rows(cursor, "conntrack_entry")[0][4:8] == (0, "tcp", "ESTABLISHED", 431999)
    assert len(rows(cursor, "mesh_peer")) == 3


def test_convergence_samples_after_the_run_are_left_out(tmp_path: Path) -> None:
    shutil.copyfile(SPOOL / "convergence.ndjson", tmp_path / "exp-edge-1.convergence.ndjson")

    cursor = store(
        tmp_path, started_at="2026-09-07T10:00:00+00:00", finished_at="2026-09-07T10:00:05.005+00:00"
    )

    assert len(rows(cursor, "state_sample")) == 3


def test_a_probe_line_in_a_convergence_spool_is_refused(tmp_path: Path) -> None:
    shutil.copyfile(SPOOL / "probe.ndjson", tmp_path / "exp-edge-1.convergence.ndjson")
    write_manifest(tmp_path)

    with pytest.raises(StoreError, match="'probe' line where the reader expects 'state'"):
        store_run(RecordingCursor(), tmp_path)


def test_every_schema_file_is_applied() -> None:
    cursor = RecordingCursor()
    apply_schema(cursor, ROOT)

    assert len(cursor.rows) == len(list((ROOT / "experiments/schema").glob("*.sql")))
    assert "probe_sample" in cursor.rows[0][0]
