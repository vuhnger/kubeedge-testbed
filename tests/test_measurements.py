from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from orchestrator.measurements import read_flow_samples, read_node_samples
from orchestrator.store import StoreError, store_run

MGEN_LOG = """20:47:59.773925 START Mgen Version 5.1.1
20:47:59.774049 ON flow>1 srcPort>51920 dst>10.43.232.8/5001
20:47:59.774066 SEND proto>UDP flow>1 seq>0 srcPort>51920 dst>10.43.232.8/5001 size>1024
20:47:59.874066 SEND proto>UDP flow>1 seq>1 srcPort>51920 dst>10.43.232.8/5001 size>1024
23:59:59.900000 SEND proto>UDP flow>1 seq>2 srcPort>51920 dst>10.43.232.8/5001 size>1024
00:00:00.100000 SEND proto>UDP flow>1 seq>3 srcPort>51920 dst>10.43.232.8/5001 size>1024
20:48:02.774066 RECV proto>UDP flow>1 seq>0 src>10.42.1.9/51920 dst>10.43.232.8/5001 size>1024
"""

NODE_SAMPLE = {
    "nodeName": "staging-edge-1",
    "environment": "staging",
    "observedAt": "2026-08-25T06:28:37.973313945Z",
    "cpuBusyJiffies": 6727,
    "cpuTotalJiffies": 79867,
    "memoryTotalBytes": 2089398272,
    "memoryAvailableBytes": 1554640896,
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


class RecordingCursor:
    def __init__(self) -> None:
        self.statements: list[tuple[str, int]] = []

    def execute(self, statement, parameters=()):
        self.statements.append((statement.split()[0], 1))

    def executemany(self, statement, parameters):
        rows = list(parameters)
        self.statements.append((statement.split()[0], len(rows)))


def test_only_send_and_receive_lines_become_samples(tmp_path: Path) -> None:
    log = tmp_path / "staging-edge-1.sender.log"
    log.write_text(MGEN_LOG)

    samples = list(read_flow_samples(log, "staging-edge-1", date(2026, 8, 25)))

    assert [sample.event for sample in samples] == ["SEND", "SEND", "SEND", "SEND", "RECV"]
    assert samples[0].sequence == 0
    assert samples[0].size_bytes == 1024
    assert samples[0].protocol == "UDP"


def test_a_run_that_crosses_midnight_keeps_going_forward(tmp_path: Path) -> None:
    log = tmp_path / "staging-edge-1.sender.log"
    log.write_text(MGEN_LOG)

    samples = list(read_flow_samples(log, "staging-edge-1", date(2026, 8, 25)))
    before_midnight = samples[2].occurred_at
    after_midnight = samples[3].occurred_at

    assert after_midnight > before_midnight, (
        "mgen logs a wall clock without a date, so a run that crosses midnight would otherwise "
        "appear to travel back in time and the partition window would not line up"
    )
    assert after_midnight.date() == date(2026, 8, 26)


def test_node_samples_carry_their_interfaces(tmp_path: Path) -> None:
    spool = tmp_path / "staging-edge-1.metrics.ndjson"
    spool.write_text(json.dumps(NODE_SAMPLE) + "\n" + "not json\n")

    samples = list(read_node_samples(spool))

    assert len(samples) == 1
    assert samples[0].node == "staging-edge-1"
    assert samples[0].interfaces[0]["sentDrops"] == 3


def test_storing_a_directory_without_a_record_is_refused(tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="not a finished run"):
        store_run(RecordingCursor(), tmp_path)


def test_a_log_that_does_not_name_its_node_is_refused(tmp_path: Path) -> None:
    (tmp_path / "run.json").write_text(
        json.dumps(
            {
                "run_id": "unit",
                "plan": "unit",
                "environment": "staging",
                "started_at": "2026-08-25T06:28:07+00:00",
                "finished_at": "2026-08-25T06:29:07+00:00",
                "cycles": [],
            }
        )
    )
    (tmp_path / "anonymous.log").write_text(MGEN_LOG)

    with pytest.raises(StoreError, match="does not name the node"):
        store_run(RecordingCursor(), tmp_path)


def test_a_complete_directory_is_stored(tmp_path: Path) -> None:
    (tmp_path / "run.json").write_text(
        json.dumps(
            {
                "run_id": "unit",
                "plan": "unit",
                "environment": "staging",
                "started_at": "2026-08-25T06:28:07+00:00",
                "finished_at": "2026-08-25T06:29:07+00:00",
                "cycles": [
                    {
                        "repetition": 1,
                        "target_node": "staging-edge-2",
                        "impaired_at": "2026-08-25T06:28:19+00:00",
                        "recovered_at": "2026-08-25T06:28:39+00:00",
                    }
                ],
            }
        )
    )
    (tmp_path / "staging-edge-1.sender.log").write_text(MGEN_LOG)
    (tmp_path / "staging-edge-1.metrics.ndjson").write_text(json.dumps(NODE_SAMPLE) + "\n")

    cursor = RecordingCursor()
    assert store_run(cursor, tmp_path) == "unit"

    inserted = {statement for statement, _ in cursor.statements}
    assert inserted == {"DELETE", "INSERT"}
    assert any(count == 5 for statement, count in cursor.statements)


def test_a_manifest_from_before_arms_existed_is_stored_as_edgemesh(tmp_path: Path) -> None:
    (tmp_path / "run.json").write_text(
        json.dumps(
            {
                "run_id": "unit",
                "plan": "unit",
                "environment": "staging",
                "started_at": "2026-08-25T06:28:07+00:00",
                "finished_at": "2026-08-25T06:29:07+00:00",
                "cycles": [
                    {
                        "repetition": 1,
                        "target_node": "staging-edge-2",
                        "impaired_at": "2026-08-25T06:28:19+00:00",
                        "recovered_at": "2026-08-25T06:28:39+00:00",
                    }
                ],
            }
        )
    )

    cursor = ParameterRecordingCursor()
    store_run(cursor, tmp_path)

    run_row = next(row for statement, row in cursor.rows if "INTO experiment_run" in statement)
    assert run_row[5:8] == ("edgemesh", "mgen", None), (
        "every run before arms existed went through EdgeMesh with MGEN; any other label would "
        "invent a baseline that was never measured"
    )
    window_row = next(row for statement, row in cursor.rows if "INTO run_window" in statement)
    assert window_row[5:] == ("partition", False)


def test_a_manifest_with_an_arm_stores_it(tmp_path: Path) -> None:
    (tmp_path / "run.json").write_text(
        json.dumps(
            {
                "run_id": "unit",
                "plan": "unit",
                "environment": "exp",
                "arm": "direct",
                "traffic_kind": "mgen",
                "protocol": "TCP",
                "started_at": "2026-08-25T06:28:07+00:00",
                "finished_at": "2026-08-25T06:29:07+00:00",
                "cycles": [
                    {
                        "repetition": 1,
                        "kind": "pod-churn",
                        "target_node": "exp-edge-2",
                        "impaired_at": "2026-08-25T06:28:19+00:00",
                        "recovered_at": "2026-08-25T06:28:39+00:00",
                        "recovery_observed": True,
                    }
                ],
            }
        )
    )

    cursor = ParameterRecordingCursor()
    store_run(cursor, tmp_path)

    run_row = next(row for statement, row in cursor.rows if "INTO experiment_run" in statement)
    assert run_row[5:8] == ("direct", "mgen", "TCP")
    window_row = next(row for statement, row in cursor.rows if "INTO run_window" in statement)
    assert window_row[5:] == ("pod-churn", True)


def test_a_spool_file_of_unknown_kind_is_refused_rather_than_skipped(tmp_path: Path) -> None:
    (tmp_path / "run.json").write_text(
        json.dumps(
            {
                "run_id": "unit",
                "plan": "unit",
                "environment": "staging",
                "started_at": "2026-08-25T06:28:07+00:00",
                "finished_at": "2026-08-25T06:29:07+00:00",
                "cycles": [],
            }
        )
    )
    (tmp_path / "staging-edge-1.mystery.ndjson").write_text("{}\n")

    with pytest.raises(StoreError, match="role 'mystery', which no reader knows"):
        store_run(RecordingCursor(), tmp_path)


class ParameterRecordingCursor:
    def __init__(self) -> None:
        self.rows: list[tuple[str, tuple]] = []

    def execute(self, statement, parameters=()):
        self.rows.append((statement, tuple(parameters)))

    def executemany(self, statement, parameters):
        for row in parameters:
            self.rows.append((statement, tuple(row)))


def test_a_small_backwards_clock_step_is_not_mistaken_for_midnight(tmp_path: Path) -> None:
    log = tmp_path / "staging-edge-1.sender.log"
    log.write_text(
        "12:00:10.000000 SEND proto>UDP flow>1 seq>0 srcPort>51920 dst>10.43.232.8/5001 size>1024\n"
        "12:00:08.000000 SEND proto>UDP flow>1 seq>1 srcPort>51920 dst>10.43.232.8/5001 size>1024\n"
        "12:00:11.000000 SEND proto>UDP flow>1 seq>2 srcPort>51920 dst>10.43.232.8/5001 size>1024\n"
    )

    samples = list(read_flow_samples(log, "staging-edge-1", date(2026, 8, 25)))

    assert [sample.occurred_at.date() for sample in samples] == [date(2026, 8, 25)] * 3, (
        "ntpd stepping the clock back two seconds is not midnight; adding a day would push every "
        "later packet out of the run window and empty the partition phases without a word"
    )
