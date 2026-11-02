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
from orchestrator.remote import RunError, load_environment

from .arms import DEFAULT_ARM
from .cluster import cloud_config, deploy, flux_documents, install_flux, pushed_head
from .topology import (
    ADDRESSES_FILE,
    addresses_from_servers,
    ansible_inventory,
    read_topology,
    read_versions,
)

OPENSTACK_TIMEOUT = 120
TERRAFORM = ("terraform", "-chdir=infra/terraform")
REQUIRED_TOOLS = ("terraform", "openstack", "ansible-playbook", "gh")
ENVIRONMENT = "exp"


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


def _up(root: Path, topology: dict) -> None:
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
    with tempfile.NamedTemporaryFile("w", suffix=".json") as inventory:
        json.dump(ansible_inventory(topology, addresses), inventory)
        inventory.flush()
        playbook = ["ansible-playbook", "site.yaml", "-i", inventory.name, "--limit"]
        _stream([*playbook, "cloud"], cwd=root / "infra/ansible")
        environment = load_environment(root, ENVIRONMENT)
        install_flux(environment, root, versions)
        documents = flux_documents(root, versions, DEFAULT_ARM, commit)
        deploy(environment, [*cloud_config(topology, addresses), *documents])
        _stream([*playbook, "edge"], cwd=root / "infra/ansible")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="testbed")
    parser.add_argument("command", choices=("addresses", "up", "versions"))
    command = parser.parse_args(argv).command
    root = Path.cwd()

    if command == "versions":
        _versions(root)
        return 0
    try:
        topology = read_topology(root)
        if command == "addresses":
            _write_addresses(root, topology)
        else:
            _up(root, topology)
    except (ValueError, RunError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
