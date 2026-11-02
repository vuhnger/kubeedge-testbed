from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path

import yaml
from orchestrator.remote import Environment, run_command

from .topology import cloud_node

FLUX_FILE = "flux.yaml"
FLUX = "sudo env KUBECONFIG=/etc/rancher/k3s/k3s.yaml flux"
FLUX_TIMEOUT = 600
APPLY_TIMEOUT = 60
GIT_TIMEOUT = 30
GITHUB_TIMEOUT = 60
GITHUB_SSH_PREFIX = "ssh://git@github.com/"
CREDENTIALS = "flux-system"
IMAGE_PREFIX = "ghcr.io/vuhnger/"
CHART_SECTIONS = ("kubeedge", "edgemesh")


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
                {"name": IMAGE_PREFIX + image.replace("_", "-"), "newTag": tag}
                for image, tag in versions["workload_images"].items()
            ]
    return documents


def cloud_config(topology: dict, addresses: dict[str, str]) -> list[dict]:
    cloud = cloud_node(topology)
    return [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "kubeedge"}},
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "cloud-node", "namespace": "kubeedge"},
            "data": {"name": cloud, "address": addresses[cloud]},
        },
    ]


def deploy(env: Environment, documents: list[dict]) -> None:
    manifest = yaml.safe_dump_all(documents)
    env.ssh(env.cloud_node, f"sudo k3s kubectl apply -f - <<'MANIFEST'\n{manifest}MANIFEST", APPLY_TIMEOUT)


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


def install_flux(env: Environment, root: Path, versions: dict) -> None:
    source = next(yaml.safe_load_all((root / FLUX_FILE).read_text()))
    url = source["spec"]["url"]
    env.ssh(env.cloud_node, f"{FLUX} install --version={versions['flux']['version']}", FLUX_TIMEOUT)
    env.ssh(
        env.cloud_node,
        f"sudo k3s kubectl -n flux-system get secret {CREDENTIALS} > /dev/null 2>&1 || "
        f"{FLUX} create secret git {CREDENTIALS} --url={url} --ssh-key-algorithm=ed25519",
        FLUX_TIMEOUT,
    )
    encoded = env.kubectl(f"-n flux-system get secret {CREDENTIALS} -o jsonpath='{{.data.identity\\.pub}}'")
    _add_deploy_key(url.removeprefix(GITHUB_SSH_PREFIX), base64.b64decode(encoded).decode())
