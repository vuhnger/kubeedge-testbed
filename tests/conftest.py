from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest
from testbed import cluster

READY = [{"type": "Ready", "status": "True"}]
WORKLOADS = "testbed-system"
NODES = {
    "cloud": {"role": "cloud", "flavor": "c1.large"},
    "edge-1": {"role": "edge", "flavor": "c1.medium", "traffic": "sender"},
    "edge-2": {"role": "edge", "flavor": "c1.medium", "traffic": "receiver"},
    "edge-3": {"role": "edge", "flavor": "c1.medium"},
}
TOPOLOGY = {"network": "dualStack", "nodes": NODES}
ADDRESSES = {"cloud": "10.0.0.1", "edge-1": "10.0.0.2", "edge-2": "10.0.0.3", "edge-3": "10.0.0.4"}
SERVERS = [{"Name": n, "Networks": {"dualStack": ["2001:db8::1", a]}} for n, a in ADDRESSES.items()]


class Clock:
    def __init__(self) -> None:
        self.current = self.started = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)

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


@pytest.fixture
def shell(monkeypatch):
    def install(answer=lambda command: ""):
        calls = []

        def run(argv, timeout):
            calls.append((argv, timeout))
            return answer(argv[-1])

        run.calls = calls
        monkeypatch.setattr(cluster, "run_command", run)
        return run

    return install


@pytest.fixture
def unit_cluster() -> cluster.Cluster:
    return cluster.Cluster(TOPOLOGY, ADDRESSES)


def an_object(kind: str, name: str, namespace: str | None = None, **body) -> dict:
    metadata = {"name": name, "generation": 1, "labels": body.pop("labels", {})}
    if namespace:
        metadata["namespace"] = namespace
    return {"kind": kind, "metadata": metadata, **body}


def a_pod(name: str, node: str, conditions: list[dict] = READY) -> dict:
    labels = {"app.kubernetes.io/name": name.split("-", maxsplit=1)[0]}
    status = {"conditions": conditions}
    return an_object("Pod", name, WORKLOADS, labels=labels, spec={"nodeName": node}, status=status)


def a_cluster_in_good_state(commit: str, image: str, nodes) -> list[dict]:
    template = {"template": {"spec": {"containers": [{"image": image}]}}}
    reconciled = {"observedGeneration": 1, "conditions": READY}
    rolled = {"observedGeneration": 1, "updatedReplicas": 1, "readyReplicas": 1}
    scheduled = {"desiredNumberScheduled": 2, "updatedNumberScheduled": 2, "numberReady": 2}
    applied = {**reconciled, "lastAppliedRevision": f"sha1:{commit}"}
    paths = {name: {"path": f"./stacks/edgemesh/{name}"} for name in ("platform", "workloads")}
    source = {**reconciled, "artifact": {"revision": f"sha1:{commit}"}}
    return [
        *(an_object("Node", node, status={"conditions": READY}) for node in nodes),
        an_object("GitRepository", "flux-system", "flux-system", spec={}, status=source),
        *(
            an_object("Kustomization", name, "flux-system", spec=spec, status=applied)
            for name, spec in paths.items()
        ),
        an_object("HelmRelease", "edgemesh", "kubeedge", status=reconciled),
        an_object("Deployment", "mgen-receiver", WORKLOADS, spec={"replicas": 1, **template}, status=rolled),
        an_object("DaemonSet", "echo", WORKLOADS, spec=template, status={**rolled, **scheduled}),
        an_object("CronJob", "service-probe", WORKLOADS, spec={"jobTemplate": {"spec": template}}),
        a_pod("echo-a", "edge-2"),
        a_pod("echo-b", "edge-1"),
    ]
