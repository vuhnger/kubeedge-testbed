from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from analysis.observations import ResourceSample, RunObservations

MINIMAL_MANIFEST = {
    "run_id": "unit",
    "plan": "unit",
    "environment": "exp",
    "arm": "edgemesh",
    "traffic_kind": "mgen",
    "started_at": "2026-08-25T06:28:07+00:00",
    "finished_at": "2026-08-25T06:29:07+00:00",
    "cycles": [],
}

START = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)


def write_manifest(directory: Path, **overrides) -> Path:
    path = directory / "run.json"
    path.write_text(json.dumps({**MINIMAL_MANIFEST, **overrides}))
    return path


def resource_samples(started_at: datetime, **overrides) -> tuple[ResourceSample, ...]:
    def sample_at(index: int) -> ResourceSample:
        fields = {
            "node": "edge",
            "observed_at": started_at + timedelta(seconds=index * 5),
            "cpu_busy_jiffies": index * 20,
            "cpu_total_jiffies": index * 500,
            "memory_total_bytes": 2_000_000_000,
            "memory_available_bytes": 1_400_000_000,
        }
        for field_name, override in overrides.items():
            fields[field_name] = override(index) if callable(override) else override
        return ResourceSample(**fields)

    return tuple(sample_at(index) for index in range(1, 9))


def an_observation(**overrides) -> RunObservations:
    return RunObservations(**{"run_id": "unit", "plan": "unit", "environment": "unit", **overrides})
