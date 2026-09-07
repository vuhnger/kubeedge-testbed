from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from conftest import RecordingCursor, write_manifest
from orchestrator.measurements import (
    ConntrackEntry,
    DnsAnswer,
    EndpointAddress,
    MeasurementError,
    MeshPeer,
    read_probe_samples,
    read_state_samples,
)
from orchestrator.store import apply_schema, store_run

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SPOOL = REPOSITORY_ROOT / "workloads" / "service-probe" / "testdata" / "spool"
PROBE_SPOOL = SPOOL / "probe.ndjson"
CONVERGENCE_SPOOL = SPOOL / "convergence.ndjson"


def test_probe_attempts_are_read_from_the_go_modules_golden_spool() -> None:
    samples = list(read_probe_samples(PROBE_SPOOL))

    assert [sample.sequence for sample in samples] == [1, 2, 3, 4, 5, 6]

    first = samples[0]
    assert first.node == "exp-edge-1"
    assert first.transport == "tcp"
    assert first.target_name == "echo.testbed-system.svc.cluster.local"
    assert first.target_port == 5003
    assert first.dns_addresses == ("10.96.0.5",)
    assert first.responder_node == "exp-edge-2"
    assert first.outcome == "success"
    assert first.failed_phase == ""

    refused = samples[1]
    assert refused.outcome == "failure"
    assert refused.failed_phase == "connect"
    assert refused.connect_error_class == "refused"

    dns_timeout = samples[2]
    assert dns_timeout.dns_addresses == ()
    assert dns_timeout.dns_error_class == "timeout"


def test_state_samples_are_read_from_the_golden_spool() -> None:
    samples = list(read_state_samples(CONVERGENCE_SPOOL))

    assert [sample.layer for sample in samples] == [
        "dns",
        "endpoints",
        "mesh",
        "conntrack",
        "dns",
        "endpoints",
        "conntrack",
    ]

    dns = samples[0]
    assert dns.service_namespace == "testbed-system"
    assert dns.service_port == 5003
    assert dns.item_count == 1
    assert dns.items == (DnsAnswer(address="10.96.0.5"),)

    endpoints = samples[1]
    assert endpoints.version == "41872"
    assert [item.ready for item in endpoints.items] == [True, False, True]
    assert all(isinstance(item, EndpointAddress) for item in endpoints.items)
    assert endpoints.items[0].endpoint_node == "exp-edge-2"

    mesh = samples[2]
    assert isinstance(mesh.items[0], MeshPeer)
    assert mesh.items[1].retransmits == 3
    assert mesh.items[1].tx_queue_bytes == 16

    conntrack = samples[3]
    first_entry = conntrack.items[0]
    assert isinstance(first_entry, ConntrackEntry)
    assert first_entry.protocol == "tcp"
    assert first_entry.state == "ESTABLISHED"
    assert first_entry.original_source == "10.0.0.2"
    assert first_entry.original_destination_port == 5003
    assert first_entry.reply_source == "10.244.1.7"
    assert first_entry.assured is True


def test_a_probe_spool_named_as_convergence_is_refused() -> None:
    with pytest.raises(MeasurementError, match="'probe' line where the reader expects 'state'"):
        list(read_state_samples(PROBE_SPOOL))


def test_state_samples_outside_the_run_window_are_left_out(tmp_path: Path) -> None:
    shutil.copyfile(CONVERGENCE_SPOOL, tmp_path / "exp-edge-1.convergence.ndjson")
    write_manifest(
        tmp_path,
        run_id="exp-run",
        environment="exp",
        started_at="2026-09-07T10:00:00+00:00",
        finished_at="2026-09-07T10:00:05.005+00:00",
    )

    cursor = RecordingCursor()
    store_run(cursor, tmp_path)

    stored = [statement for statement, _ in cursor.rows if "INSERT INTO state_sample" in statement]
    assert len(stored) == 3, (
        "the convergence spool is append-only, so only the samples observed inside the run window "
        "belong to this run"
    )


def test_probe_samples_are_stored_without_window_filtering(tmp_path: Path) -> None:
    shutil.copyfile(PROBE_SPOOL, tmp_path / "exp-edge-1.probe.ndjson")
    write_manifest(
        tmp_path,
        run_id="exp-run",
        environment="exp",
        started_at="2026-09-07T10:00:00+00:00",
        finished_at="2026-09-07T10:00:00.001+00:00",
    )

    cursor = RecordingCursor()
    store_run(cursor, tmp_path)

    stored = [row for statement, row in cursor.rows if "INSERT INTO probe_sample" in statement]
    assert len(stored) == 6, (
        "the probe file is written once per run, so every attempt is stored regardless of the narrow window"
    )
    assert stored[0][9] == ["10.96.0.5"]


def test_conntrack_items_are_stored_against_their_state_sample(tmp_path: Path) -> None:
    shutil.copyfile(CONVERGENCE_SPOOL, tmp_path / "exp-edge-1.convergence.ndjson")
    write_manifest(
        tmp_path,
        run_id="exp-run",
        environment="exp",
        started_at="2026-09-07T10:00:00+00:00",
        finished_at="2026-09-07T10:00:05.021+00:00",
    )

    cursor = RecordingCursor()
    store_run(cursor, tmp_path)

    entries = [row for statement, row in cursor.rows if "INTO conntrack_entry" in statement]
    assert len(entries) == 3
    assert entries[0][4] == 0
    assert entries[0][5] == "tcp"

    peers = [row for statement, row in cursor.rows if "INTO mesh_peer" in statement]
    assert len(peers) == 3


def test_the_service_probe_schema_is_applied(tmp_path: Path) -> None:
    cursor = RecordingCursor()
    apply_schema(cursor, REPOSITORY_ROOT)

    applied = [statement for statement, _ in cursor.rows]
    assert any("probe_sample" in statement for statement in applied)
    assert any("state_sample" in statement for statement in applied)
    assert any("conntrack_entry" in statement for statement in applied)

    schema_directory = REPOSITORY_ROOT / "experiments" / "schema"
    files = sorted(schema_directory.glob("*.sql"))
    assert schema_directory / "005-service-probe.sql" in files
    assert all(path.read_text().strip() for path in files)
