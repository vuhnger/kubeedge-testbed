from __future__ import annotations

from collections.abc import Callable

import pytest
from conftest import a_cluster_in_good_state, an_object
from testbed.preflight import (
    Expected,
    Host,
    Snapshot,
    deployment_failures,
    guard_failures,
    preflight_failures,
    stalled_files,
)

COMMIT = "abc123"
IMAGE = "ghcr.io/vuhnger/service-probe:sha-1"
NAMESPACE = "testbed-system"
NOT_READY = [{"type": "Ready", "status": "False"}]
EXPECTED = Expected(
    COMMIT, "edgemesh", frozenset({IMAGE}), frozenset({"cloud", "edge-1", "edge-2"}), "edge-2"
)
TEMPLATE = {"template": {"spec": {"containers": [{"image": IMAGE}]}}}


def healthy() -> list[dict]:
    return a_cluster_in_good_state(COMMIT, IMAGE, EXPECTED.nodes)


def healthy_hosts() -> dict[str, Host]:
    return {
        "cloud": Host(clock_offset=0.1),
        "edge-1": Host(free_bytes=10**9, qdisc="fq_codel", warden=True, agent=True),
        "edge-2": Host(free_bytes=10**9, qdisc="fq_codel", warden=True, agent=True),
    }


def find(objects: list[dict], kind: str, name: str) -> dict:
    return next(item for item in objects if item["kind"] == kind and item["metadata"]["name"] == name)


def test_a_healthy_cluster_passes_every_check() -> None:
    snapshot = Snapshot(tuple(healthy()), healthy_hosts())

    assert preflight_failures(snapshot, EXPECTED) == []
    assert guard_failures(snapshot, EXPECTED, "echo", traffic_running=False) == []


def remove_node(objects: list[dict]) -> None:
    objects.remove(find(objects, "Node", "edge-1"))


def platform_less(objects: list[dict]) -> None:
    objects.remove(find(objects, "HelmRelease", "edgemesh"))
    objects.append(an_object("DaemonSet", "edgemesh-agent", "kubeedge", spec=TEMPLATE, status={}))


def unpinned_cronjob(objects: list[dict]) -> None:
    find(objects, "CronJob", "service-probe")["spec"] = {
        "jobTemplate": {"spec": {"template": {"spec": {"containers": [{"image": "other:latest"}]}}}}
    }


DEPLOYMENT_CASES: dict[str, tuple[Callable[[list[dict]], object], str]] = {
    "old source": (
        lambda o: find(o, "GitRepository", "flux-system")["status"]["artifact"].update(revision="sha1:old"),
        "has fetched 'sha1:old'",
    ),
    "old apply": (
        lambda o: find(o, "Kustomization", "workloads")["status"].update(lastAppliedRevision="sha1:old"),
        "Kustomization workloads has not applied commit",
    ),
    "other stack": (
        lambda o: find(o, "Kustomization", "platform")["spec"].update(path="./stacks/direct/platform"),
        "deploys ./stacks/direct/platform, not edgemesh",
    ),
    "release failing": (
        lambda o: find(o, "HelmRelease", "edgemesh")["status"].update(conditions=NOT_READY),
        "HelmRelease edgemesh is not Ready",
    ),
    "generation not observed": (
        lambda o: find(o, "Kustomization", "workloads")["metadata"].update(generation=2),
        "Kustomization workloads is not Ready",
    ),
    "node missing": (remove_node, "Node edge-1 is not in the cluster"),
    "node not ready": (
        lambda o: find(o, "Node", "edge-1").update(status={"conditions": NOT_READY}),
        "Node edge-1 is not Ready",
    ),
    "deployment rolling": (
        lambda o: find(o, "Deployment", "mgen-receiver")["status"].update(readyReplicas=0),
        "Deployment mgen-receiver has not rolled out",
    ),
    "daemonset without pods": (
        lambda o: find(o, "DaemonSet", "echo")["status"].update(desiredNumberScheduled=0),
        "DaemonSet echo has not rolled out",
    ),
    "unpinned deployment": (
        lambda o: find(o, "Deployment", "mgen-receiver")["spec"].update(
            template={"spec": {"containers": [{"image": "other:latest"}]}}
        ),
        "runs other:latest, which versions.yaml does not pin",
    ),
    "unpinned template": (unpinned_cronjob, "CronJob service-probe runs other:latest"),
    "agent without a mesh": (platform_less, "DaemonSet edgemesh-agent is still there"),
}


@pytest.mark.parametrize(("mutate", "message"), DEPLOYMENT_CASES.values(), ids=list(DEPLOYMENT_CASES))
def test_a_deployment_that_is_not_what_was_asked_for_keeps_the_run_waiting(mutate, message: str) -> None:
    objects = healthy()
    mutate(objects)

    assert any(message in failure for failure in deployment_failures(Snapshot(tuple(objects)), EXPECTED))


HOST_CASES: dict[str, tuple[dict, str]] = {
    "silent": ({"edge-2": Host(error="no route to host")}, "edge-2 does not answer over SSH: no route"),
    "clock": ({"edge-1": Host(clock_offset=1.5, free_bytes=10**9)}, "edge-1's clock is 1.50s off"),
    "disk": ({"edge-1": Host(free_bytes=1024, warden=True)}, "edge-1 has 1024 bytes free"),
    "netem": ({"edge-1": Host(free_bytes=10**9, qdisc="netem")}, "edge-1 still has a netem qdisc"),
    "warden": ({"edge-2": Host(free_bytes=10**9)}, "netem-warden is not running on edge-2"),
}


@pytest.mark.parametrize(("change", "message"), HOST_CASES.values(), ids=list(HOST_CASES))
def test_a_host_that_would_spoil_the_run_is_refused(change: dict, message: str) -> None:
    snapshot = Snapshot(tuple(healthy()), {**healthy_hosts(), **change})

    assert any(message in failure for failure in preflight_failures(snapshot, EXPECTED))


def test_a_silent_host_is_never_reported_as_having_no_netem_or_no_warden() -> None:
    snapshot = Snapshot(tuple(healthy()), {**healthy_hosts(), "edge-2": Host(error="no route")})

    assert [failure for failure in preflight_failures(snapshot, EXPECTED) if "edge-2" in failure] == [
        "edge-2 does not answer over SSH: no route"
    ]


def test_an_agent_process_without_a_mesh_release_is_refused() -> None:
    objects = healthy()
    objects.remove(find(objects, "HelmRelease", "edgemesh"))

    failures = preflight_failures(Snapshot(tuple(objects), healthy_hosts()), EXPECTED)

    assert "edge-1 still runs edgemesh-agent without an EdgeMesh HelmRelease" in failures


def test_a_job_in_the_namespace_holds_the_lock() -> None:
    objects = [*healthy(), an_object("Job", "traffic", NAMESPACE)]

    failures = preflight_failures(Snapshot(tuple(objects), healthy_hosts()), EXPECTED)

    assert failures == ["Job traffic exists, so another run holds the lock or left it behind"]


@pytest.mark.parametrize(
    ("gone", "message"),
    [("echo-a", "no Ready echo pod on the fault target edge-2"), ("echo-b", "on any node other than edge-2")],
)
def test_the_fault_needs_an_echo_on_the_target_and_another_elsewhere(gone: str, message: str) -> None:
    objects = healthy()
    objects.remove(find(objects, "Pod", gone))

    assert any(
        message in failure
        for failure in preflight_failures(Snapshot(tuple(objects), healthy_hosts()), EXPECTED)
    )


def test_the_guard_waits_for_the_target_pod_the_nodes_and_the_traffic_job() -> None:
    objects = healthy()
    find(objects, "Node", "edge-1")["status"] = {"conditions": NOT_READY}
    find(objects, "Pod", "echo-a")["status"] = {"conditions": NOT_READY}

    assert guard_failures(Snapshot(tuple(objects)), EXPECTED, "echo", traffic_running=True) == [
        "Node edge-1 is not Ready",
        "no Ready echo pod on edge-2",
        "Job traffic is not active",
    ]

    objects = [*healthy(), an_object("Job", "traffic", NAMESPACE, status={"active": 1})]
    assert guard_failures(Snapshot(tuple(objects)), EXPECTED, "echo", traffic_running=True) == []


def test_a_file_that_stopped_growing_is_named() -> None:
    before = {("edge-1", "/a"): 5, ("edge-2", "/b"): 5}
    after = {("edge-1", "/a"): 6, ("edge-2", "/b"): 5}

    assert stalled_files(before, after) == ["/b on edge-2 stopped growing"]
    assert stalled_files({}, after) == []
