from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from conftest import NODES, WORKLOADS, a_cluster_in_good_state, an_object
from testbed.cluster import (
    Expected,
    Host,
    RunError,
    Snapshot,
    deployment_failures,
    guard_failures,
    netem_apply,
    netem_window,
    preflight_failures,
    read_snapshot,
    spool_mark,
    spool_samples,
    stalled_files,
)

IMAGE = "ghcr.io/vuhnger/service-probe:sha-1"
NOT_READY = {"conditions": [{"type": "Ready", "status": "False"}]}
EXPECTED = Expected("abc123", "edgemesh", frozenset({IMAGE}), frozenset(NODES), "edge-2")
OTHER = {"containers": [{"image": "other:latest"}]}
SPOOL = "/srv/testbed/metrics.ndjson"


def healthy():
    edge = Host(free_bytes=10**9, qdisc="fq_codel", warden=True, agent=True)
    hosts = {"cloud": Host(clock_offset=0.1), "edge-1": edge, "edge-2": edge, "edge-3": edge}
    return a_cluster_in_good_state("abc123", IMAGE, NODES), hosts


def change(kind, name, **fields):
    def apply(objects, hosts):
        target = next(o for o in objects if o["kind"] == kind and o["metadata"]["name"] == name)
        for path, value in fields.items():
            *parents, leaf = path.split("__")
            holder = target
            for key in parents:
                holder = holder[key]
            holder[leaf] = value

    return apply


def remove(kind, name):
    return lambda objects, hosts: objects.__setitem__(
        slice(None), [o for o in objects if (o["kind"], o["metadata"]["name"]) != (kind, name)]
    )


def host(node, found):
    return lambda objects, hosts: hosts.__setitem__(node, found)


def add(created):
    return lambda objects, hosts: objects.append(created)


CASES = {
    "healthy": (lambda objects, hosts: None, None),
    "old source": (change("GitRepository", "flux-system", status__artifact__revision="old"), "fetched 'old'"),
    "old apply": (
        change("Kustomization", "workloads", status__lastAppliedRevision="sha1:old"),
        "workloads has not applied",
    ),
    "other stack": (
        change("Kustomization", "platform", spec__path="./stacks/direct/platform"),
        "not edgemesh",
    ),
    "release failing": (
        change("HelmRelease", "edgemesh", status__conditions=NOT_READY["conditions"]),
        "edgemesh is not Ready",
    ),
    "generation not observed": (
        change("Kustomization", "workloads", metadata__generation=2),
        "workloads is not Ready",
    ),
    "node not ready": (change("Node", "edge-1", status=NOT_READY), "Node edge-1 is not Ready"),
    "unpinned daemonset": (change("DaemonSet", "echo", spec__template__spec=OTHER), "runs other:latest"),
    "unpinned cronjob": (
        change("CronJob", "service-probe", spec__jobTemplate__spec__template__spec=OTHER),
        "CronJob service-probe runs other:latest",
    ),
    "deployment rolling": (
        change("Deployment", "mgen-receiver", status__readyReplicas=0),
        "mgen-receiver has not rolled out",
    ),
    "daemonset without pods": (
        change("DaemonSet", "echo", status__desiredNumberScheduled=0),
        "echo has not rolled out",
    ),
    "missing node": (remove("Node", "edge-1"), "Node edge-1 is not in the cluster"),
    "agent without mesh release": (
        remove("HelmRelease", "edgemesh"),
        "edge-1 still runs edgemesh-agent without an EdgeMesh HelmRelease",
    ),
    "daemonset without mesh release": (
        lambda objects, hosts: (
            remove("HelmRelease", "edgemesh")(objects, hosts),
            add(an_object("DaemonSet", "edgemesh-agent", "kubeedge", spec={}, status={}))(objects, hosts),
        ),
        "DaemonSet edgemesh-agent is still there without an EdgeMesh HelmRelease",
    ),
    "skewed clock": (host("edge-1", Host(clock_offset=1.5, free_bytes=10**9)), "edge-1's clock is 1.50s off"),
    "full disk": (host("edge-1", Host(free_bytes=1024, warden=True)), "edge-1 has 1024 bytes free"),
    "no warden": (host("edge-2", Host(free_bytes=10**9)), "netem-warden is not running on edge-2"),
    "silent host": (host("edge-2", Host(error="no route")), "edge-2 does not answer over SSH: no route"),
    "leftover qdisc": (
        host("edge-1", Host(free_bytes=10**9, qdisc="netem")),
        "edge-1 still has a netem qdisc",
    ),
    "running job": (add(an_object("Job", "traffic", WORKLOADS)), "another run holds the lock"),
    "no echo on target": (remove("Pod", "echo-a"), "on the fault target edge-2"),
    "no echo elsewhere": (remove("Pod", "echo-b"), "on any node other than edge-2"),
}


@pytest.mark.parametrize(("mutate", "message"), CASES.values(), ids=list(CASES))
def test_preflight_lists_every_reason_the_run_must_not_start(mutate, message) -> None:
    objects, hosts = healthy()
    mutate(objects, hosts)

    failures = preflight_failures(Snapshot(tuple(objects), hosts), EXPECTED)

    assert (failures == []) if message is None else any(message in failure for failure in failures)


def test_the_deployment_wait_ignores_the_hosts_and_the_run_lock() -> None:
    objects, _ = healthy()

    assert deployment_failures(Snapshot((*objects, an_object("Job", "traffic", WORKLOADS))), EXPECTED) == []


def test_the_guard_waits_for_the_target_pod_the_nodes_and_the_traffic_job_and_flags_a_stalled_file() -> None:
    objects, _ = healthy()
    change("Node", "edge-1", status=NOT_READY)(objects, {})
    change("Pod", "echo-a", status=NOT_READY)(objects, {})

    assert guard_failures(Snapshot(tuple(objects)), EXPECTED, "echo", traffic_running=True) == [
        "Node edge-1 is not Ready",
        "no Ready echo pod on edge-2",
        "Job traffic is not active",
    ]
    running = an_object("Job", "traffic", WORKLOADS, status={"active": 1})
    assert guard_failures(Snapshot((*healthy()[0], running)), EXPECTED, "echo", traffic_running=True) == []
    before = {("edge-1", "/a"): 5, ("edge-2", "/b"): 5}
    assert stalled_files(before, {("edge-1", "/a"): 6, ("edge-2", "/b"): 5}) == [
        "/b on edge-2 stopped growing"
    ]
    assert stalled_files({}, before) == []


def test_a_host_is_read_from_one_ssh_and_a_failure_stays_an_ssh_failure(
    shell, monkeypatch, unit_cluster
) -> None:
    monkeypatch.setattr("time.time", lambda: 1000.0)
    objects = json.dumps({"items": []})
    shell(
        lambda c: (
            "1003.5\n2048\nnetem\n1\n0\n"
            if c.startswith("jq")
            else "999.0\n"
            if c.startswith("date")
            else objects
        )
    )

    hosts = read_snapshot(unit_cluster).hosts

    assert hosts["edge-1"] == Host(
        clock_offset=3.5, free_bytes=2097152, qdisc="netem", warden=True, agent=False
    )
    assert hosts["cloud"] == Host(clock_offset=1.0)

    def answer(command: str) -> str:
        if command.startswith("jq"):
            raise RunError("no route to host", 255)
        return objects if "get " in command else "not a number\n"

    shell(answer)
    assert "no route to host" in read_snapshot(unit_cluster).hosts["edge-1"].error
    shell(lambda c: "not a number\n" if not c.startswith("sudo") else objects)
    assert "unreadable answer" in read_snapshot(unit_cluster).hosts["edge-1"].error


def test_a_partition_is_confirmed_by_the_node_going_silent_and_refused_when_it_still_answers(
    shell, clock, unit_cluster
) -> None:
    def fail(code):
        def raised(command: str) -> str:
            raise RunError("ssh failed", code)

        return raised

    issued = shell(fail(255))
    netem_apply(unit_cluster, "edge-1", 30)
    assert [argv[-1] for argv, _ in issued.calls] == ["/usr/local/bin/netem-hold eth0 30 loss 100%", "true"]
    shell()
    with pytest.raises(RunError, match="still answers management traffic"):
        netem_apply(unit_cluster, "edge-1", 30)
    shell(fail(127))
    with pytest.raises(RunError, match="ssh failed"):
        netem_apply(unit_cluster, "edge-1", 30)


@pytest.mark.parametrize(
    ("stamps", "message"),
    [
        ("impaired 1787572801.25\nrestored 1787572806.75\n", None),
        ("impaired 1787572801.25\n", "stamped only"),
        ("impaired \nrestored 1787572806.75\n", "unreadable window stamp"),
    ],
)
def test_the_window_is_read_from_the_stamps_the_node_wrote(
    shell, clock, unit_cluster, stamps, message
) -> None:
    shell(lambda command: stamps)
    if message:
        with pytest.raises(RunError, match=message):
            netem_window(unit_cluster, "edge-1")
        return

    impaired_at, restored_at = netem_window(unit_cluster, "edge-1")

    assert impaired_at == datetime(2026, 8, 24, 12, 0, 1, 250000, tzinfo=UTC)
    assert (restored_at - impaired_at).total_seconds() == 5.5


def test_only_the_bytes_after_the_mark_are_copied_and_a_spool_the_cap_emptied_fails_the_run(
    shell, unit_cluster
) -> None:
    shell(
        lambda c: "37\n" if c.startswith("[ ! -f ") else "4096\n" if c.startswith("wc -c") else "a sample\n"
    )

    marks = spool_mark(unit_cluster, ("edge-1",), SPOOL)

    assert marks == {"edge-1": 37}
    assert spool_samples(unit_cluster, "edge-1", SPOOL, 37) == "a sample\n"
    shell(lambda command: "12\n")
    with pytest.raises(RunError, match="held 5000 at the start"):
        spool_samples(unit_cluster, "edge-1", SPOOL, 5000)
