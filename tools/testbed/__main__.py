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

from .topology import ADDRESSES_FILE, addresses_from_servers, ansible_inventory, read_topology

OPENSTACK_TIMEOUT = 120
TERRAFORM = ("terraform", "-chdir=infra/terraform")


def _versions(root: Path) -> None:
    for section, values in yaml.safe_load((root / "versions.yaml").read_text()).items():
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
    missing = [tool for tool in ("terraform", "openstack", "ansible-playbook") if not shutil.which(tool)]
    if missing:
        raise ValueError(f"{missing} not found; run 'brew install terraform openstackclient' and 'uv sync'")
    _stream([*TERRAFORM, "init", "-input=false"])
    _stream([*TERRAFORM, "apply"])
    addresses = _write_addresses(root, topology)
    for address in addresses.values():
        subprocess.run(["ssh-keygen", "-R", address], capture_output=True, check=False)
    with tempfile.NamedTemporaryFile("w", suffix=".json") as inventory:
        json.dump(ansible_inventory(topology, addresses), inventory)
        inventory.flush()
        _stream(["ansible-playbook", "site.yaml", "-i", inventory.name], cwd=root / "infra/ansible")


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
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
