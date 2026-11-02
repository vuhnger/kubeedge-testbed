from __future__ import annotations

import base64
import json
import shlex
import subprocess
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml

from .config import (
    CLOUD_ROLE,
    EDGE_ROLE,
    SSH_USER_BY_ROLE,
    TRAFFIC_ROLE_LABEL,
    cloud_node,
    read_addresses,
    read_topology,
)
from .preflight import WORKLOADS_NAMESPACE, Host, Snapshot

SSH_OPTIONS = [
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "ControlMaster=no",
    "-o",
    "ControlPath=none",
    "-o",
    "StrictHostKeyChecking=accept-new",
]
SSH_TRANSPORT_FAILURE = 255
COMMAND_TIMEOUT = 60
KUBECTL_TIMEOUT = 30
LOG_COPY_TIMEOUT = 300
REACHABILITY_TIMEOUT = 300
GIT_TIMEOUT = 30
GITHUB_TIMEOUT = 60
FLUX_TIMEOUT = 600
APPLY_TIMEOUT = 60

DATA_INTERFACE = "eth0"
SETTLE = 1
PROBE_TIMEOUT = 8
CONFIRMATION = 5
WINDOW_TIMEOUT = 15
HOLD_PROGRAM = "/usr/local/bin/netem-hold"
WINDOW_FILE = f"/srv/testbed/netem/{DATA_INTERFACE}.window"
SPOOL_DIRECTORY = "/srv/testbed"
READ_EDGE_HOST = (
    f"jq -n now; df -k {SPOOL_DIRECTORY} | awk 'END {{print $4}}'; "
    f"tc qdisc show dev {DATA_INTERFACE} | head -1 | cut -d' ' -f2; "
    "pgrep -x netem-warden | wc -l; pgrep -x edgemesh-agent | wc -l"
)
READ_CLOUD_HOST = "date +%s.%N"
BYTES_IN_A_KIBIBYTE = 1024

KINDS = (
    "nodes,gitrepositories.source.toolkit.fluxcd.io,kustomizations.kustomize.toolkit.fluxcd.io,"
    "helmreleases.helm.toolkit.fluxcd.io,deployments,daemonsets,cronjobs,jobs,pods"
)
FLUX_FILE = "flux.yaml"
FLUX = "sudo env KUBECONFIG=/etc/rancher/k3s/k3s.yaml flux"
GITHUB_SSH_PREFIX = "ssh://git@github.com/"
CREDENTIALS = "flux-system"
IMAGE_PREFIX = "ghcr.io/vuhnger/"
CHART_SECTIONS = ("kubeedge", "edgemesh")


class RunError(RuntimeError):
    pass


class CommandFailed(RunError):
    def __init__(self, message: str, exit_code: int | None = None) -> None:
        super().__init__(message)
        self.exit_code = exit_code

    @property
    def was_answered_by_the_node(self) -> bool:
        return self.exit_code not in (None, SSH_TRANSPORT_FAILURE)


def now() -> datetime:
    return datetime.now(UTC)


def run_command(argv: list[str], timeout: int) -> str:
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as error:
        raise CommandFailed(f"{shlex.join(argv)} timed out after {timeout}s") from error
    if completed.returncode != 0:
        raise CommandFailed(
            f"{shlex.join(argv)} exited with {completed.returncode}: {completed.stderr.strip()}",
            exit_code=completed.returncode,
        )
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
        nodes = self.topology["nodes"]
        return tuple(sorted(name for name, node in nodes.items() if node["role"] == EDGE_ROLE))

    def traffic_node(self, role: str) -> str:
        for name, node in self.topology["nodes"].items():
            if node.get("traffic") == role:
                return name
        raise RunError(f"topology.yaml declares no node with '{TRAFFIC_ROLE_LABEL}: {role}'")

    def ssh(self, node: str, command: str, timeout: int = COMMAND_TIMEOUT) -> str:
        user = SSH_USER_BY_ROLE[self.topology["nodes"][node]["role"]]
        target = f"{user}@{self.addresses[node]}"
        jump = f"{SSH_USER_BY_ROLE[CLOUD_ROLE]}@{self.addresses[self.cloud_node]}"
        proxy = ["-o", f"ProxyJump={jump}"] if jump != target else []
        return run_command(["ssh", *SSH_OPTIONS, *proxy, target, command], timeout)

    def kubectl(self, arguments: str, timeout: int = KUBECTL_TIMEOUT) -> str:
        return self.ssh(self.cloud_node, f"sudo k3s kubectl {arguments}", timeout)

    def send_manifest(self, verb: str, documents: list[dict]) -> None:
        manifest = yaml.safe_dump_all(documents)
        self.kubectl(f"{verb} -f - <<'MANIFEST'\n{manifest}MANIFEST", APPLY_TIMEOUT)


def load_cluster(root: Path) -> Cluster:
    topology = read_topology(root)
    return Cluster(topology, read_addresses(root, topology))


def read_objects(cluster: Cluster) -> Snapshot:
    return Snapshot(tuple(json.loads(cluster.kubectl(f"get {KINDS} -A -o json"))["items"]))


def _read_host(cluster: Cluster, node: str) -> Host:
    is_edge = node in cluster.edge_nodes
    before = time.time()
    try:
        answer = cluster.ssh(node, READ_EDGE_HOST if is_edge else READ_CLOUD_HOST)
    except CommandFailed as error:
        return Host(error=str(error))
    after = time.time()
    lines = [line.strip() for line in answer.splitlines()]
    try:
        clock = float(lines[0])
        offset = max(clock - after, before - clock, 0.0)
        if not is_edge:
            return Host(clock_offset=offset)
        return Host(
            clock_offset=offset,
            free_bytes=int(lines[1]) * BYTES_IN_A_KIBIBYTE,
            qdisc=lines[2],
            warden=lines[3] != "0",
            agent=lines[4] != "0",
        )
    except (IndexError, ValueError):
        return Host(error=f"unreadable answer {answer!r}")


def read_snapshot(cluster: Cluster) -> Snapshot:
    objects = read_objects(cluster).objects
    return Snapshot(objects, {node: _read_host(cluster, node) for node in cluster.topology["nodes"]})


def netem_apply(cluster: Cluster, node: str, hold_seconds: int) -> None:
    try:
        cluster.ssh(node, f"{HOLD_PROGRAM} {DATA_INTERFACE} {hold_seconds} loss 100%", CONFIRMATION)
    except CommandFailed as error:
        if error.was_answered_by_the_node:
            raise
    time.sleep(SETTLE)
    try:
        cluster.ssh(node, "true", PROBE_TIMEOUT)
    except CommandFailed:
        return
    raise CommandFailed(
        f"{node} still answers management traffic after a full partition was applied, "
        "so the impairment did not take effect and the measurement would be meaningless"
    )


def netem_clear(cluster: Cluster, node: str) -> None:
    command = (
        f"if tc qdisc del dev {DATA_INTERFACE} root 2>/dev/null; then "
        f"printf 'restored %s\\n' \"$(jq -n now)\" >> {WINDOW_FILE}; fi; true"
    )
    deadline = time.monotonic() + REACHABILITY_TIMEOUT
    while True:
        try:
            cluster.ssh(node, command)
            return
        except CommandFailed:
            if time.monotonic() >= deadline:
                raise
            time.sleep(5)


def netem_window(cluster: Cluster, node: str) -> tuple[datetime, datetime]:
    deadline = time.monotonic() + WINDOW_TIMEOUT
    while True:
        stamps: dict[str, datetime] = {}
        for line in cluster.ssh(node, f"cat {WINDOW_FILE} 2>/dev/null || true").splitlines():
            event, _, epoch = line.strip().partition(" ")
            try:
                stamps.setdefault(event, datetime.fromtimestamp(float(epoch), UTC))
            except ValueError as error:
                raise CommandFailed(f"{node} wrote an unreadable window stamp '{line}'") from error
        if "impaired" in stamps and "restored" in stamps:
            return stamps["impaired"], stamps["restored"]
        if time.monotonic() >= deadline:
            missing = sorted({"impaired", "restored"} - stamps.keys())
            raise CommandFailed(
                f"{node} has no {missing} stamp after {WINDOW_TIMEOUT}s, and a partition is only "
                "measured when the node stamped when the impairment took effect and when it was lifted"
            )
        time.sleep(1)


def pods_on(cluster: Cluster, node: str, app: str) -> list[tuple[str, str, bool]]:
    listing = cluster.kubectl(
        f"-n {WORKLOADS_NAMESPACE} get pods -l app.kubernetes.io/name={app} "
        f"--field-selector spec.nodeName={node} -o json"
    )
    return [
        (
            pod["metadata"]["uid"],
            pod["metadata"]["name"],
            any(
                item["type"] == "Ready" and item["status"] == "True"
                for item in (pod.get("status") or {}).get("conditions") or ()
            ),
        )
        for pod in json.loads(listing)["items"]
    ]


def spool_mark(cluster: Cluster, nodes: tuple[str, ...], path: str) -> dict[str, int]:
    quoted = shlex.quote(path)
    return {
        node: int(
            cluster.ssh(
                node, f"[ ! -f {quoted} ] || : > {quoted}; wc -c < {quoted} 2>/dev/null || true"
            ).strip()
            or 0
        )
        for node in nodes
    }


def file_size(cluster: Cluster, node: str, path: str) -> int:
    return int(cluster.ssh(node, f"wc -c < {shlex.quote(path)} 2>/dev/null || true").strip() or 0)


def spool_samples(cluster: Cluster, node: str, path: str, marked: int) -> str:
    size = file_size(cluster, node, path)
    if size < marked:
        raise CommandFailed(
            f"{path} on {node} holds {size} bytes but held {marked} when the run started, so the size "
            "cap emptied it during the run and the lines this run appended before that are gone; rerun it"
        )
    return cluster.ssh(
        node, f"tail -c +{marked + 1} {shlex.quote(path)} 2>/dev/null || true", LOG_COPY_TIMEOUT
    )


def pinned_images(versions: dict) -> dict[str, str]:
    return {IMAGE_PREFIX + image.replace("_", "-"): tag for image, tag in versions["workload_images"].items()}


def pushed_head(root: Path) -> str:
    commit = run_command(["git", "-C", str(root), "rev-parse", "HEAD"], GIT_TIMEOUT).strip()
    branches = run_command(["git", "-C", str(root), "branch", "-r", "--contains", commit], GIT_TIMEOUT)
    if not branches.strip():
        raise ValueError(f"commit {commit} is not pushed, and Flux can only deploy a pushed commit")
    return commit


def flux_documents(root: Path, versions: dict, stack: str, commit: str) -> list[dict]:
    if not (root / "stacks" / stack).is_dir():
        raise ValueError(f"stacks/{stack} does not exist")
    documents = list(yaml.safe_load_all((root / FLUX_FILE).read_text()))
    for document in documents:
        spec, name = document["spec"], document["metadata"]["name"]
        if document["kind"] == "GitRepository":
            spec["ref"] = {"commit": commit}
            continue
        spec["path"] = f"./stacks/{stack}/{name}"
        if name == "platform":
            spec["postBuild"] = {
                "substitute": {
                    f"{section.upper()}_VERSION": versions[section]["version"] for section in CHART_SECTIONS
                }
            }
        else:
            spec["images"] = [
                {"name": image, "newTag": tag} for image, tag in pinned_images(versions).items()
            ]
    return documents


def cloud_config(cluster: Cluster) -> list[dict]:
    cloud = cluster.cloud_node
    return [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "kubeedge"}},
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "cloud-node", "namespace": "kubeedge"},
            "data": {"name": cloud, "address": cluster.addresses[cloud]},
        },
    ]


def deploy(cluster: Cluster, root: Path, versions: dict, stack: str, commit: str) -> None:
    documents = flux_documents(root, versions, stack, commit)
    cluster.send_manifest("apply", [*cloud_config(cluster), *documents])


def _add_deploy_key(repository: str, public_key: str) -> None:
    listed = run_command(
        ["gh", "repo", "deploy-key", "list", "--repo", repository, "--json", "key"], GITHUB_TIMEOUT
    )
    if " ".join(public_key.split()[:2]) in {entry["key"] for entry in json.loads(listed)}:
        return
    added = subprocess.run(
        ["gh", "repo", "deploy-key", "add", "-", "--repo", repository, "--title", "testbed flux"],
        input=public_key,
        capture_output=True,
        text=True,
        timeout=GITHUB_TIMEOUT,
        check=False,
    )
    if added.returncode != 0:
        raise ValueError(f"gh repo deploy-key add failed: {added.stderr.strip()}")


def install_flux(cluster: Cluster, root: Path, versions: dict) -> None:
    source = next(yaml.safe_load_all((root / FLUX_FILE).read_text()))
    url = source["spec"]["url"]
    cloud = cluster.cloud_node
    cluster.ssh(cloud, f"{FLUX} install --version={versions['flux']['version']}", FLUX_TIMEOUT)
    cluster.ssh(
        cloud,
        f"sudo k3s kubectl -n flux-system get secret {CREDENTIALS} > /dev/null 2>&1 || "
        f"{FLUX} create secret git {CREDENTIALS} --url={url} --ssh-key-algorithm=ed25519",
        FLUX_TIMEOUT,
    )
    encoded = cluster.kubectl(
        f"-n flux-system get secret {CREDENTIALS} -o jsonpath='{{.data.identity\\.pub}}'"
    )
    _add_deploy_key(url.removeprefix(GITHUB_SSH_PREFIX), base64.b64decode(encoded).decode())
