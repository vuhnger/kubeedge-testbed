from __future__ import annotations

import argparse
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from .cluster import Cluster, RunError, deploy, install_flux, pushed_head
from .config import (
    ADDRESSES_FILE,
    DEFAULT_STACK,
    addresses_from_servers,
    ansible_inventory,
    read_topology,
    read_versions,
)
from .results import ResultsError
from .run import run_experiment, write_report

OPENSTACK_TIMEOUT = 120
TERRAFORM = ("terraform", "-chdir=infra/terraform")
REQUIRED_TOOLS = ("terraform", "openstack", "ansible-playbook", "gh")


def _versions(root: Path) -> None:
    for section, values in read_versions(root).items():
        for key, value in values.items():
            print(f"{section}_{key}".upper() + f"={shlex.quote(str(value))}")


def _write_addresses(root: Path, topology: dict) -> dict[str, str]:
    listing = subprocess.run(
        ["openstack", "--os-cloud", "nrec", "server", "list", "-f", "json"],
        capture_output=True,
        text=True,
        timeout=OPENSTACK_TIMEOUT,
        check=False,
    )
    if listing.returncode != 0:
        raise ValueError(f"openstack server list failed: {listing.stderr.strip()}")
    addresses = addresses_from_servers(json.loads(listing.stdout), topology)
    path = root / ADDRESSES_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(addresses))
    print(f"wrote {path}")
    return addresses


def _stream(argv: list[str], cwd: Path | None = None) -> None:
    if subprocess.run(argv, cwd=cwd, check=False).returncode != 0:
        raise ValueError(f"{shlex.join(argv)} failed")


def _up(root: Path) -> None:
    topology = read_topology(root)
    missing = [tool for tool in REQUIRED_TOOLS if not shutil.which(tool)]
    if missing:
        raise ValueError(
            f"{missing} not found; run 'brew install terraform openstackclient gh' and 'uv sync'"
        )
    commit = pushed_head(root)
    _stream([*TERRAFORM, "init", "-input=false"])
    _stream([*TERRAFORM, "apply"])
    addresses = _write_addresses(root, topology)
    for address in addresses.values():
        subprocess.run(["ssh-keygen", "-R", address], capture_output=True, check=False)
    versions = read_versions(root)
    cluster = Cluster(topology, addresses)
    with tempfile.NamedTemporaryFile("w", suffix=".json") as inventory:
        json.dump(ansible_inventory(topology, addresses), inventory)
        inventory.flush()
        playbook = ["ansible-playbook", "site.yaml", "-i", inventory.name, "--limit"]
        _stream([*playbook, "cloud"], cwd=root / "infra/ansible")
        install_flux(cluster, root, versions)
        deploy(cluster, root, versions, DEFAULT_STACK, commit)
        _stream([*playbook, "edge"], cwd=root / "infra/ansible")


def _run(root: Path, path: Path | None) -> None:
    if path is None:
        print(
            "\n".join(str(item.relative_to(root)) for item in sorted((root / "experiments").glob("*.yaml")))
        )
        return
    print(f"wrote {write_report(run_experiment(root, path))}")


def _analyse(path: Path | None) -> None:
    if path is None:
        raise ValueError("analyse needs a results directory, such as results/<run-id>")
    print(f"wrote {write_report(path)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="testbed")
    parser.add_argument("command", choices=("addresses", "up", "run", "analyse", "versions"))
    parser.add_argument("path", nargs="?", type=Path)
    arguments = parser.parse_args(argv)
    root = Path.cwd()
    try:
        if arguments.command == "versions":
            _versions(root)
        elif arguments.command == "addresses":
            _write_addresses(root, read_topology(root))
        elif arguments.command == "up":
            _up(root)
        elif arguments.command == "run":
            _run(root, arguments.path)
        else:
            _analyse(arguments.path)
    except (ValueError, RunError, ResultsError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
