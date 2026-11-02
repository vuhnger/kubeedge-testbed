from __future__ import annotations

from dataclasses import dataclass, field

WORKLOADS_NAMESPACE = "testbed-system"
PLATFORM_NAMESPACE = "kubeedge"
TRAFFIC_JOB = "traffic"
APP_LABEL = "app.kubernetes.io/name"
CLOCK_LIMIT_SECONDS = 1.0
SPOOL_FREE_BYTES = 300 * 1024 * 1024


@dataclass(frozen=True)
class Host:
    error: str = ""
    clock_offset: float = 0.0
    free_bytes: int | None = None
    qdisc: str = ""
    warden: bool = False
    agent: bool = False


@dataclass(frozen=True)
class Snapshot:
    objects: tuple[dict, ...]
    hosts: dict[str, Host] = field(default_factory=dict)

    def of(self, kind: str, namespace: str | None = None) -> list[dict]:
        return [
            document
            for document in self.objects
            if document["kind"] == kind and namespace in (None, document["metadata"].get("namespace"))
        ]


@dataclass(frozen=True)
class Expected:
    commit: str
    stack: str
    images: frozenset[str]
    nodes: frozenset[str]
    fault_node: str | None = None


def _name(document: dict) -> str:
    return f"{document['kind']} {document['metadata']['name']}"


def _condition_ready(document: dict) -> bool:
    conditions = (document.get("status") or {}).get("conditions") or ()
    return any(item["type"] == "Ready" and item["status"] == "True" for item in conditions)


def _reconciled(document: dict) -> bool:
    observed = (document.get("status") or {}).get("observedGeneration")
    return observed == document["metadata"].get("generation") and _condition_ready(document)


def _rolled_out(workload: dict) -> bool:
    status = workload.get("status") or {}
    if status.get("observedGeneration") != workload["metadata"].get("generation"):
        return False
    if workload["kind"] == "Deployment":
        wanted = workload["spec"]["replicas"]
        return status.get("updatedReplicas") == wanted and status.get("readyReplicas") == wanted
    wanted = status.get("desiredNumberScheduled", 0)
    return (
        wanted > 0 and status.get("updatedNumberScheduled") == wanted and status.get("numberReady") == wanted
    )


def _pod_template(workload: dict) -> dict:
    spec = workload["spec"]
    return (spec["jobTemplate"]["spec"] if workload["kind"] == "CronJob" else spec)["template"]["spec"]


def _flux_failures(snapshot: Snapshot, expected: Expected) -> list[str]:
    failures = [
        f"{_name(document)} is not Ready"
        for kind in ("GitRepository", "Kustomization", "HelmRelease")
        for document in snapshot.of(kind)
        if not _reconciled(document)
    ]
    for source in snapshot.of("GitRepository"):
        revision = ((source.get("status") or {}).get("artifact") or {}).get("revision", "")
        if source["metadata"]["name"] == "flux-system" and expected.commit not in revision:
            failures.append(f"Flux has fetched '{revision}', not commit {expected.commit}")
    for applied in snapshot.of("Kustomization"):
        name = applied["metadata"]["name"]
        if applied["spec"].get("path") != f"./stacks/{expected.stack}/{name}":
            failures.append(f"{_name(applied)} deploys {applied['spec'].get('path')}, not {expected.stack}")
        if expected.commit not in (applied.get("status") or {}).get("lastAppliedRevision", ""):
            failures.append(f"{_name(applied)} has not applied commit {expected.commit}")
    return failures


def _node_failures(snapshot: Snapshot, expected: Expected) -> list[str]:
    nodes = snapshot.of("Node")
    missing = sorted(expected.nodes - {node["metadata"]["name"] for node in nodes})
    return [f"Node {name} is not in the cluster" for name in missing] + [
        f"{_name(node)} is not Ready" for node in nodes if not _condition_ready(node)
    ]


def _workload_failures(snapshot: Snapshot, expected: Expected) -> list[str]:
    failures = []
    for kind in ("Deployment", "DaemonSet", "CronJob"):
        for workload in snapshot.of(kind, WORKLOADS_NAMESPACE):
            if kind != "CronJob" and not _rolled_out(workload):
                failures.append(f"{_name(workload)} has not rolled out")
            failures += [
                f"{_name(workload)} runs {container['image']}, which versions.yaml does not pin"
                for container in _pod_template(workload)["containers"]
                if container["image"] not in expected.images
            ]
    return failures


def _mesh_is_absent(snapshot: Snapshot) -> bool:
    return not any(release["metadata"]["name"] == "edgemesh" for release in snapshot.of("HelmRelease"))


def deployment_failures(snapshot: Snapshot, expected: Expected) -> list[str]:
    failures = [
        *_flux_failures(snapshot, expected),
        *_node_failures(snapshot, expected),
        *_workload_failures(snapshot, expected),
    ]
    if _mesh_is_absent(snapshot):
        failures += [
            f"{_name(daemon)} is still there without an EdgeMesh HelmRelease"
            for daemon in snapshot.of("DaemonSet", PLATFORM_NAMESPACE)
            if daemon["metadata"]["name"] == "edgemesh-agent"
        ]
    return failures


def _host_failures(snapshot: Snapshot, expected: Expected) -> list[str]:
    failures = []
    for name, host in sorted(snapshot.hosts.items()):
        if host.error:
            failures.append(f"{name} does not answer over SSH: {host.error}")
            continue
        if host.clock_offset > CLOCK_LIMIT_SECONDS:
            failures.append(f"{name}'s clock is {host.clock_offset:.2f}s off this machine's")
        if host.free_bytes is not None and host.free_bytes < SPOOL_FREE_BYTES:
            failures.append(f"{name} has {host.free_bytes} bytes free for its spool")
        if host.qdisc == "netem":
            failures.append(f"{name} still has a netem qdisc from an earlier run")
        if host.agent and _mesh_is_absent(snapshot):
            failures.append(f"{name} still runs edgemesh-agent without an EdgeMesh HelmRelease")
    target = snapshot.hosts.get(expected.fault_node or "")
    if target and not target.error and not target.warden:
        failures.append(f"netem-warden is not running on {expected.fault_node}")
    return failures


def ready_pod_nodes(snapshot: Snapshot, app: str) -> set[str]:
    return {
        pod["spec"].get("nodeName")
        for pod in snapshot.of("Pod", WORKLOADS_NAMESPACE)
        if (pod["metadata"].get("labels") or {}).get(APP_LABEL) == app and _condition_ready(pod)
    }


def preflight_failures(snapshot: Snapshot, expected: Expected) -> list[str]:
    failures = [*deployment_failures(snapshot, expected), *_host_failures(snapshot, expected)]
    failures += [
        f"{_name(job)} exists, so another run holds the lock or left it behind"
        for job in snapshot.of("Job", WORKLOADS_NAMESPACE)
    ]
    if expected.fault_node:
        echoes = ready_pod_nodes(snapshot, "echo")
        if expected.fault_node not in echoes:
            failures.append(f"no Ready echo pod on the fault target {expected.fault_node}")
        if not echoes - {expected.fault_node}:
            failures.append(f"no Ready echo pod on any node other than {expected.fault_node}")
    return failures


def stalled_files(before: dict[tuple[str, str], int], after: dict[tuple[str, str], int]) -> list[str]:
    return [
        f"{path} on {node} stopped growing"
        for (node, path), size in after.items()
        if size <= before.get((node, path), -1)
    ]


def guard_failures(
    snapshot: Snapshot, expected: Expected, target_pods: str, traffic_running: bool
) -> list[str]:
    failures = _node_failures(snapshot, expected)
    if expected.fault_node not in ready_pod_nodes(snapshot, target_pods):
        failures.append(f"no Ready {target_pods} pod on {expected.fault_node}")
    if traffic_running:
        running = [
            job
            for job in snapshot.of("Job", WORKLOADS_NAMESPACE)
            if job["metadata"]["name"] == TRAFFIC_JOB and (job.get("status") or {}).get("active")
        ]
        if not running:
            failures.append(f"Job {TRAFFIC_JOB} is not active")
    return failures
