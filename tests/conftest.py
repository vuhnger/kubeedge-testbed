from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from testbed import cluster
from testbed.results import ResourceSample, RunObservations

CLOUD = {"role": "cloud", "flavor": "c1.large"}
EDGE = {"role": "edge", "flavor": "c1.medium"}
TOPOLOGY = {
    "key_pair": "test",
    "availability_zone": "unit",
    "network": "dualStack",
    "nodes": {"unit-cloud-1": CLOUD, "unit-edge-1": EDGE},
}
SERVERS = [
    {
        "Name": "unit-edge-1",
        "Networks": {"dualStack": ["158.37.66.204", "2001:700:2:8200::2412"]},
    },
    {
        "Name": "unit-cloud-1",
        "Networks": {"dualStack": ["2001:700:2:8200::25f1", "158.39.48.141"]},
    },
    {"Name": "someone-else", "Networks": {"dualStack": ["158.39.48.1"]}},
]
ADDRESSES = {"unit-edge-1": "158.37.66.204", "unit-cloud-1": "158.39.48.141"}
WORKLOADS = "testbed-system"
READY = [{"type": "Ready", "status": "True"}]
FLAVOR = "c1.medium"
UNIT_TOPOLOGY = {
    "nodes": {
        "cloud": {"role": "cloud", "flavor": FLAVOR},
        "edge-1": {"role": "edge", "flavor": FLAVOR, "traffic": "sender"},
        "edge-2": {"role": "edge", "flavor": FLAVOR, "traffic": "receiver"},
        "edge-3": {"role": "edge", "flavor": FLAVOR},
    }
}
UNIT_ADDRESSES = {"cloud": "10.0.0.1", "edge-1": "10.0.0.2", "edge-2": "10.0.0.3", "edge-3": "10.0.0.4"}

MINIMAL_MANIFEST = {
    "run_id": "unit",
    "experiment": {"name": "unit"},
    "stack": "edgemesh",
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
    return RunObservations(**{"run_id": "unit", "experiment": "unit", **overrides})


class Clock:
    def __init__(self) -> None:
        self.current = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)
        self.started = self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)

    def monotonic(self) -> float:
        return (self.current - self.started).total_seconds()


@pytest.fixture
def clock(monkeypatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(time, "sleep", fake.advance)
    monkeypatch.setattr(time, "monotonic", fake.monotonic)
    monkeypatch.setattr(cluster, "now", lambda: fake.current)
    return fake


class Shell:
    def __init__(self, answer) -> None:
        self.answer = answer
        self.calls: list[tuple[list[str], int]] = []

    def __call__(self, argv: list[str], timeout: int) -> str:
        self.calls.append((argv, timeout))
        return self.answer(argv[-1])

    @property
    def commands(self) -> list[str]:
        return [argv[-1] for argv, _ in self.calls]


@pytest.fixture
def shell(monkeypatch):
    def install(answer=lambda command: "") -> Shell:
        installed = Shell(answer)
        monkeypatch.setattr(cluster, "run_command", installed)
        return installed

    return install


@pytest.fixture
def unit_cluster() -> cluster.Cluster:
    return cluster.Cluster(UNIT_TOPOLOGY, UNIT_ADDRESSES)


def an_object(kind: str, name: str, namespace: str | None = None, **body) -> dict:
    metadata = {"name": name, "generation": 1, "labels": body.pop("labels", {})}
    if namespace:
        metadata["namespace"] = namespace
    return {"kind": kind, "metadata": metadata, **body}


def reconciled(**status) -> dict:
    return {"observedGeneration": 1, "conditions": READY, **status}


def a_pod(name: str, node: str, conditions: list[dict] = READY) -> dict:
    return an_object(
        "Pod",
        name,
        WORKLOADS,
        labels={"app.kubernetes.io/name": name.split("-", maxsplit=1)[0]},
        spec={"nodeName": node},
        status={"conditions": conditions},
    )


def a_cluster_in_good_state(commit: str, image: str, nodes) -> list[dict]:
    template = {"template": {"spec": {"containers": [{"image": image}]}}}
    rolled_out = {
        "observedGeneration": 1,
        "desiredNumberScheduled": 2,
        "updatedNumberScheduled": 2,
        "numberReady": 2,
    }
    return [
        *(an_object("Node", node, status={"conditions": READY}) for node in nodes),
        an_object(
            "GitRepository",
            "flux-system",
            "flux-system",
            spec={},
            status=reconciled(artifact={"revision": f"sha1:{commit}"}),
        ),
        *(
            an_object(
                "Kustomization",
                name,
                "flux-system",
                spec={"path": f"./stacks/edgemesh/{name}"},
                status=reconciled(lastAppliedRevision=f"sha1:{commit}"),
            )
            for name in ("platform", "workloads")
        ),
        an_object("HelmRelease", "edgemesh", "kubeedge", status=reconciled()),
        an_object(
            "Deployment",
            "mgen-receiver",
            WORKLOADS,
            spec={"replicas": 1, **template},
            status={"observedGeneration": 1, "updatedReplicas": 1, "readyReplicas": 1},
        ),
        an_object("DaemonSet", "echo", WORKLOADS, spec=template, status=rolled_out),
        an_object("CronJob", "service-probe", WORKLOADS, spec={"jobTemplate": {"spec": template}}),
        a_pod("echo-a", "edge-2"),
        a_pod("echo-b", "edge-1"),
    ]
