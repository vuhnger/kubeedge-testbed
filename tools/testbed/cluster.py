from __future__ import annotations

import base64
import json
import shlex
import subprocess
import time
from collections import namedtuple
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml

from .config import SSH_USER, cloud_node, read_addresses, read_topology

SSH_OPTIONS = [
    part
    for option in ("BatchMode=yes", "ConnectTimeout=10", "ControlMaster=no", "ControlPath=none")
    for part in ("-o", option)
] + ["-o", "StrictHostKeyChecking=accept-new"]
SSH_TRANSPORT_FAILURE = 255
GIT_DIFF_FOUND_CHANGES = 1
DATA_INTERFACE = "eth0"
WINDOW_FILE = f"/srv/testbed/netem/{DATA_INTERFACE}.window"
READ_EDGE_HOST = (
    f"jq -n now; df -k /srv/testbed | awk 'END {{print $4}}'; "
    f"tc qdisc show dev {DATA_INTERFACE} | head -1 | cut -d' ' -f2; "
    "pgrep -x netem-warden | wc -l; pgrep -x edgemesh-agent | wc -l"
)
KINDS = (
    "nodes,gitrepositories.source.toolkit.fluxcd.io,kustomizations.kustomize.toolkit.fluxcd.io,"
    "helmreleases.helm.toolkit.fluxcd.io,deployments,daemonsets,cronjobs,jobs,pods"
)
FLUX = "sudo env KUBECONFIG=/etc/rancher/k3s/k3s.yaml flux"
IMAGE_PREFIX = "ghcr.io/vuhnger/"
IMAGE_SOURCES = {"mgen": "workloads/mgen", "service_probe": "workloads/service-probe"}

WORKLOADS = "testbed-system"
TRAFFIC_JOB = "traffic"
CLOCK_LIMIT_SECONDS = 1.0
SPOOL_FREE_BYTES = 300 * 1024 * 1024

Host = namedtuple(
    "Host", "error clock_offset free_bytes qdisc warden agent", defaults=("", 0.0, None, "", False, False)
)
Snapshot = namedtuple("Snapshot", "objects hosts", defaults=({},))
Expected = namedtuple("Expected", "commit stack images nodes fault_node", defaults=(None,))


class RunError(RuntimeError):
    def __init__(self, message: str, exit_code: int | None = None) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def now() -> datetime:
    return datetime.now(UTC)


def run_command(argv: list[str], timeout: int) -> str:
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as error:
        raise RunError(f"{shlex.join(argv)} timed out after {timeout}s") from error
    if completed.returncode != 0:
        message = f"{shlex.join(argv)} exited with {completed.returncode}: {completed.stderr.strip()}"
        raise RunError(message, completed.returncode)
    return completed.stdout


@dataclass(frozen=True)
class Cluster:
    topology: dict
    addresses: dict[str, str]

    @property
    def cloud_node(self) -> str:
        return cloud_node(self.topology)

    @property
    def edge_nodes(self) -> tuple[str, ...]:
        return tuple(sorted(name for name, node in self.topology["nodes"].items() if node["role"] == "edge"))

    def traffic_node(self, role: str) -> str:
        for name, node in self.topology["nodes"].items():
            if node.get("traffic") == role:
                return name
        raise RunError(f"topology.yaml declares no node with 'traffic: {role}'")

    def ssh(self, node: str, command: str, timeout: int = 60) -> str:
        target = f"{SSH_USER[self.topology['nodes'][node]['role']]}@{self.addresses[node]}"
        jump = f"{SSH_USER['cloud']}@{self.addresses[self.cloud_node]}"
        proxy = ["-o", f"ProxyJump={jump}"] if jump != target else []
        return run_command(["ssh", *SSH_OPTIONS, *proxy, target, command], timeout)

    def kubectl(self, arguments: str, timeout: int = 30) -> str:
        return self.ssh(self.cloud_node, f"sudo k3s kubectl {arguments}", timeout)

    def send_manifest(self, verb: str, documents: list[dict]) -> None:
        self.kubectl(f"{verb} -f - <<'MANIFEST'\n{yaml.safe_dump_all(documents)}MANIFEST", 60)


def load_cluster(root: Path) -> Cluster:
    topology = read_topology(root)
    return Cluster(topology, read_addresses(root, topology))


def read_objects(cluster: Cluster) -> Snapshot:
    return Snapshot(tuple(json.loads(cluster.kubectl(f"get {KINDS} -A -o json"))["items"]))


def _read_host(cluster: Cluster, node: str) -> Host:
    edge = node in cluster.edge_nodes
    before = time.time()
    try:
        answer = cluster.ssh(node, READ_EDGE_HOST if edge else "date +%s.%N")
    except RunError as error:
        return Host(error=str(error))
    after = time.time()
    lines = [line.strip() for line in answer.splitlines()]
    try:
        clock = float(lines[0])
        host = Host(clock_offset=max(clock - after, before - clock, 0.0))
        if edge:
            host = host._replace(
                free_bytes=int(lines[1]) * 1024, qdisc=lines[2], warden=lines[3] != "0", agent=lines[4] != "0"
            )
    except (IndexError, ValueError):
        return Host(error=f"unreadable answer {answer!r}")
    return host


def read_snapshot(cluster: Cluster) -> Snapshot:
    objects = read_objects(cluster).objects
    return Snapshot(objects, {node: _read_host(cluster, node) for node in cluster.topology["nodes"]})


def netem_apply(cluster: Cluster, node: str, hold_seconds: int) -> None:
    try:
        cluster.ssh(node, f"/usr/local/bin/netem-hold {DATA_INTERFACE} {hold_seconds} loss 100%", 5)
    except RunError as error:
        if error.exit_code not in (None, SSH_TRANSPORT_FAILURE):
            raise
    time.sleep(1)
    try:
        cluster.ssh(node, "true", 8)
    except RunError:
        return
    raise RunError(f"{node} still answers management traffic after a full partition, so netem did not apply")


def netem_clear(cluster: Cluster, node: str) -> None:
    command = (
        f"if tc qdisc del dev {DATA_INTERFACE} root 2>/dev/null; then "
        f"printf 'restored %s\\n' \"$(jq -n now)\" >> {WINDOW_FILE}; fi; true"
    )
    deadline = time.monotonic() + 300
    while True:
        try:
            cluster.ssh(node, command)
            return
        except RunError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(5)


def netem_window(cluster: Cluster, node: str) -> tuple[datetime, datetime]:
    deadline = time.monotonic() + 15
    while True:
        stamps: dict[str, datetime] = {}
        for line in cluster.ssh(node, f"cat {WINDOW_FILE} 2>/dev/null || true").splitlines():
            event, _, epoch = line.strip().partition(" ")
            try:
                stamps.setdefault(event, datetime.fromtimestamp(float(epoch), UTC))
            except ValueError as error:
                raise RunError(f"{node} wrote an unreadable window stamp '{line}'") from error
        if "impaired" in stamps and "restored" in stamps:
            return stamps["impaired"], stamps["restored"]
        if time.monotonic() >= deadline:
            raise RunError(f"{node} stamped only {sorted(stamps)} within 15s, so the partition has no window")
        time.sleep(1)


def pods_on(cluster: Cluster, node: str, app: str) -> list[tuple[str, str, bool]]:
    selector = f"-l app.kubernetes.io/name={app} --field-selector spec.nodeName={node}"
    listing = json.loads(cluster.kubectl(f"-n {WORKLOADS} get pods {selector} -o json"))
    return [(pod["metadata"]["uid"], pod["metadata"]["name"], _ready(pod)) for pod in listing["items"]]


def file_size(cluster: Cluster, node: str, path: str) -> int:
    return int(cluster.ssh(node, f"wc -c < {shlex.quote(path)} 2>/dev/null || true").strip() or 0)


def spool_mark(cluster: Cluster, nodes: tuple[str, ...], path: str) -> dict[str, int]:
    quoted = shlex.quote(path)
    command = f"[ ! -f {quoted} ] || : > {quoted}; wc -c < {quoted} 2>/dev/null || true"
    return {node: int(cluster.ssh(node, command).strip() or 0) for node in nodes}


def spool_samples(cluster: Cluster, node: str, path: str, marked: int) -> str:
    size = file_size(cluster, node, path)
    if size < marked:
        raise RunError(
            f"{path} on {node} holds {size} bytes but held {marked} at the start; the cap emptied it"
        )
    return cluster.ssh(node, f"tail -c +{marked + 1} {shlex.quote(path)} 2>/dev/null || true", 300)


def pinned_images(versions: dict) -> dict[str, str]:
    return {IMAGE_PREFIX + image.replace("_", "-"): tag for image, tag in versions["workload_images"].items()}


def repository_failures(root: Path, versions: dict) -> list[str]:
    git = ["git", "-C", str(root)]
    failures = []
    if run_command([*git, "status", "--porcelain"], 30).strip():
        failures.append("the tree is not clean, so the run would not deploy what it records")
    for image, source in IMAGE_SOURCES.items():
        tag = versions["workload_images"][image]
        commit = tag.removeprefix("sha-")
        if commit == tag:
            failures.append(f"{image} pins '{tag}', which does not name the commit it was built from")
            continue
        try:
            run_command([*git, "diff", "--quiet", commit, "HEAD", "--", source], 30)
        except RunError as error:
            changed = error.exit_code == GIT_DIFF_FOUND_CHANGES
            failures.append(
                f"{source} changed since {tag}" if changed else f"cannot compare {source}: {error}"
            )
    return failures


def pushed_head(root: Path) -> str:
    git = ["git", "-C", str(root)]
    commit = run_command([*git, "rev-parse", "HEAD"], 30).strip()
    if not run_command([*git, "branch", "-r", "--contains", commit], 30).strip():
        raise ValueError(f"commit {commit} is not pushed, and Flux can only deploy a pushed commit")
    return commit


def flux_documents(root: Path, versions: dict, stack: str, commit: str) -> list[dict]:
    if not (root / "stacks" / stack).is_dir():
        raise ValueError(f"stacks/{stack} does not exist")
    documents = list(yaml.safe_load_all((root / "flux.yaml").read_text()))
    for document in documents:
        spec, name = document["spec"], document["metadata"]["name"]
        if document["kind"] == "GitRepository":
            spec["ref"] = {"commit": commit}
            continue
        spec["path"] = f"./stacks/{stack}/{name}"
        if name == "platform":
            charts = {
                chart.upper() + "_VERSION": versions[chart]["version"] for chart in ("kubeedge", "edgemesh")
            }
            spec["postBuild"] = {"substitute": charts}
        else:
            spec["images"] = [
                {"name": image, "newTag": tag} for image, tag in pinned_images(versions).items()
            ]
    return documents


def deploy(cluster: Cluster, root: Path, versions: dict, stack: str, commit: str) -> None:
    cloud = cluster.cloud_node
    config = [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "kubeedge"}},
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "cloud-node", "namespace": "kubeedge"},
            "data": {"name": cloud, "address": cluster.addresses[cloud]},
        },
    ]
    cluster.send_manifest("apply", [*config, *flux_documents(root, versions, stack, commit)])


def install_flux(cluster: Cluster, root: Path, versions: dict) -> None:
    url = next(yaml.safe_load_all((root / "flux.yaml").read_text()))["spec"]["url"]
    cloud, secret = cluster.cloud_node, "flux-system"
    cluster.ssh(cloud, f"{FLUX} install --version={versions['flux']['version']}", 600)
    create = f"{FLUX} create secret git {secret} --url={url} --ssh-key-algorithm=ed25519"
    cluster.ssh(
        cloud, f"sudo k3s kubectl -n flux-system get secret {secret} > /dev/null 2>&1 || {create}", 600
    )
    encoded = cluster.kubectl(f"-n flux-system get secret {secret} -o jsonpath='{{.data.identity\\.pub}}'")
    public_key, repository = base64.b64decode(encoded).decode(), url.removeprefix("ssh://git@github.com/")
    listed = run_command(["gh", "repo", "deploy-key", "list", "--repo", repository, "--json", "key"], 60)
    if " ".join(public_key.split()[:2]) in {entry["key"] for entry in json.loads(listed)}:
        return
    add = ["gh", "repo", "deploy-key", "add", "-", "--repo", repository, "--title", "testbed flux"]
    added = subprocess.run(add, input=public_key, capture_output=True, text=True, timeout=60, check=False)
    if added.returncode != 0:
        raise ValueError(f"gh repo deploy-key add failed: {added.stderr.strip()}")


def _of(snapshot: Snapshot, kind: str, namespace: str | None = None) -> list[dict]:
    return [
        d
        for d in snapshot.objects
        if d["kind"] == kind and namespace in (None, d["metadata"].get("namespace"))
    ]


def _name(document: dict) -> str:
    return f"{document['kind']} {document['metadata']['name']}"


def _ready(document: dict) -> bool:
    conditions = (document.get("status") or {}).get("conditions") or ()
    return any(item["type"] == "Ready" and item["status"] == "True" for item in conditions)


def _reconciled(document: dict) -> bool:
    observed = (document.get("status") or {}).get("observedGeneration")
    return observed == document["metadata"].get("generation") and _ready(document)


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


def _mesh_is_absent(snapshot: Snapshot) -> bool:
    return not any(release["metadata"]["name"] == "edgemesh" for release in _of(snapshot, "HelmRelease"))


def node_failures(snapshot: Snapshot, expected: Expected) -> list[str]:
    nodes = _of(snapshot, "Node")
    missing = sorted(expected.nodes - {node["metadata"]["name"] for node in nodes})
    return [f"Node {name} is not in the cluster" for name in missing] + [
        f"{_name(node)} is not Ready" for node in nodes if not _ready(node)
    ]


def deployment_failures(snapshot: Snapshot, expected: Expected) -> list[str]:
    failures = [
        f"{_name(d)} is not Ready"
        for kind in ("GitRepository", "Kustomization", "HelmRelease")
        for d in _of(snapshot, kind)
        if not _reconciled(d)
    ]
    for source in _of(snapshot, "GitRepository"):
        revision = ((source.get("status") or {}).get("artifact") or {}).get("revision", "")
        if source["metadata"]["name"] == "flux-system" and expected.commit not in revision:
            failures.append(f"Flux has fetched '{revision}', not commit {expected.commit}")
    for applied in _of(snapshot, "Kustomization"):
        if applied["spec"].get("path") != f"./stacks/{expected.stack}/{applied['metadata']['name']}":
            failures.append(f"{_name(applied)} deploys {applied['spec'].get('path')}, not {expected.stack}")
        if expected.commit not in (applied.get("status") or {}).get("lastAppliedRevision", ""):
            failures.append(f"{_name(applied)} has not applied commit {expected.commit}")
    failures += node_failures(snapshot, expected)
    for kind in ("Deployment", "DaemonSet", "CronJob"):
        for workload in _of(snapshot, kind, WORKLOADS):
            if kind != "CronJob" and not _rolled_out(workload):
                failures.append(f"{_name(workload)} has not rolled out")
            spec = workload["spec"]
            pod = (spec["jobTemplate"]["spec"] if kind == "CronJob" else spec)["template"]["spec"]
            failures += [
                f"{_name(workload)} runs {c['image']}, which versions.yaml does not pin"
                for c in pod["containers"]
                if c["image"] not in expected.images
            ]
    if _mesh_is_absent(snapshot):
        failures += [
            f"{_name(d)} is still there without an EdgeMesh HelmRelease"
            for d in _of(snapshot, "DaemonSet", "kubeedge")
            if d["metadata"]["name"] == "edgemesh-agent"
        ]
    return failures


def ready_pod_nodes(snapshot: Snapshot, app: str) -> set[str]:
    return {
        pod["spec"].get("nodeName")
        for pod in _of(snapshot, "Pod", WORKLOADS)
        if (pod["metadata"].get("labels") or {}).get("app.kubernetes.io/name") == app and _ready(pod)
    }


def preflight_failures(snapshot: Snapshot, expected: Expected) -> list[str]:
    failures = deployment_failures(snapshot, expected)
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
    failures += [
        f"{_name(j)} exists, so another run holds the lock or left it"
        for j in _of(snapshot, "Job", WORKLOADS)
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
        for (node, path), s in after.items()
        if s <= before.get((node, path), -1)
    ]


def guard_failures(
    snapshot: Snapshot, expected: Expected, target_pods: str, traffic_running: bool
) -> list[str]:
    failures = node_failures(snapshot, expected)
    if expected.fault_node not in ready_pod_nodes(snapshot, target_pods):
        failures.append(f"no Ready {target_pods} pod on {expected.fault_node}")
    jobs = _of(snapshot, "Job", WORKLOADS)
    if traffic_running and not any(
        j["metadata"]["name"] == TRAFFIC_JOB and (j.get("status") or {}).get("active") for j in jobs
    ):
        failures.append(f"Job {TRAFFIC_JOB} is not active")
    return failures
