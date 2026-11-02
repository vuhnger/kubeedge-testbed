from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import ADDRESSES, NODES, SERVERS, TOPOLOGY
from testbed.__main__ import main
from testbed.cluster import flux_documents
from testbed.config import (
    addresses_from_servers,
    ansible_inventory,
    read_addresses,
    read_experiment,
    read_topology,
    read_versions,
)

ROOT = Path(__file__).resolve().parents[1]
STACKS = sorted(path.name for path in (ROOT / "stacks").iterdir())
PARTITION = {"kind": "partition", "node": "edge-1", "hold_seconds": 30, "recover_seconds": 60}
IDLE = {"stack": "edgemesh", "traffic": "none"}


def experiment(**changes) -> dict:
    return {"stack": "edgemesh", "traffic": "mgen", "fault": PARTITION, **changes}


def test_the_committed_topology_and_experiments_are_valid_and_the_image_matches_openwrt() -> None:
    topology, versions = read_topology(ROOT), read_versions(ROOT)
    openwrt = versions["openwrt"]
    prefix = f"openwrt-{openwrt['release']}-{openwrt['target'].replace('/', '-')}-"
    assert versions["vm_images"]["edge"].startswith(prefix), "publish a new image, update versions.yaml"
    paths = sorted((ROOT / "experiments").glob("*.yaml"))
    assert paths
    assert all(read_experiment(path, topology) for path in paths)


@pytest.mark.parametrize(
    "nodes", [{"edge-1": NODES["edge-1"]}, {**NODES, "cloud-2": NODES["cloud"]}, {"x": {"role": "fog"}}]
)
def test_a_topology_without_exactly_one_cloud_node_is_rejected(tmp_path: Path, nodes: dict) -> None:
    (tmp_path / "topology.yaml").write_text(yaml.safe_dump({"nodes": nodes}))

    with pytest.raises(ValueError, match="exactly one cloud node"):
        read_topology(tmp_path)


@pytest.mark.parametrize(
    ("servers", "message"),
    [
        ([*SERVERS, {"Name": "someone-else", "Networks": {}}], None),
        (SERVERS[1:], "OpenStack lists"),
        ([*SERVERS, SERVERS[0]], "OpenStack lists"),
        ([*SERVERS[:3], {"Name": "edge-3", "Networks": {}}], "no IPv4 address"),
    ],
)
def test_addresses_are_the_ipv4_entry_and_a_listing_that_does_not_match_the_topology_is_refused(
    servers, message
) -> None:
    if message:
        with pytest.raises(ValueError, match=message):
            addresses_from_servers(servers, TOPOLOGY)
    else:
        assert addresses_from_servers(servers, TOPOLOGY) == ADDRESSES


def test_a_missing_addresses_file_says_what_to_run(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="testbed up"):
        read_addresses(tmp_path, TOPOLOGY)


def test_the_inventory_gives_each_node_its_address_user_and_labels_and_jumps_through_the_cloud_node() -> None:
    groups = ansible_inventory(TOPOLOGY, ADDRESSES)["all"]["children"]

    assert groups["edge"]["hosts"]["edge-1"] == {
        "ansible_host": "10.0.0.2",
        "ansible_user": "root",
        "testbed_labels": {
            "testbed.thesis.uio.no/role": "edge",
            "testbed.thesis.uio.no/traffic-role": "sender",
        },
    }
    assert groups["cloud"]["hosts"]["cloud"]["ansible_user"] == "debian"
    assert "ProxyJump=debian@10.0.0.1" in groups["edge"]["vars"]["ansible_ssh_common_args"]


def test_versions_survive_the_eval_in_the_image_scripts(monkeypatch, capsys) -> None:
    monkeypatch.chdir(ROOT)
    assert main(["versions"]) == 0
    script = f'{capsys.readouterr().out}\nprintf %s "$VM_IMAGES_CLOUD"'
    printed = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout

    assert printed == read_versions(ROOT)["vm_images"]["cloud"]


@pytest.mark.parametrize("stack", STACKS)
def test_flux_deploys_each_stack_at_the_commit_with_the_pinned_versions(stack: str) -> None:
    source, platform, workloads = flux_documents(ROOT, read_versions(ROOT), stack, "abc123")
    asked = {n for p in (ROOT / "platform").glob("*.yaml") for n in re.findall(r"\$\{(\w+)\}", p.read_text())}
    used = set(
        re.findall(r"image: (\S+)", "".join(p.read_text() for p in (ROOT / "workloads").glob("*.yaml")))
    )

    assert source["spec"]["ref"] == {"commit": "abc123"}
    for document, name in ((platform, "platform"), (workloads, "workloads")):
        assert document["spec"]["path"] == f"./stacks/{stack}/{name}"
        assert (ROOT / document["spec"]["path"] / "kustomization.yaml").exists()
    assert asked == set(platform["spec"]["postBuild"]["substitute"])
    assert used == {image["name"] for image in workloads["spec"]["images"]}


def test_flux_refuses_a_stack_that_does_not_exist() -> None:
    with pytest.raises(ValueError, match="stacks/mesh-less"):
        flux_documents(ROOT, read_versions(ROOT), "mesh-less", "abc123")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (experiment(plan="x"), "plan"),
        (IDLE, "idle experiment"),
        ({**IDLE, "baseline_seconds": 9, "fault": PARTITION}, "idle"),
        ({"stack": "edgemesh", "traffic": "mgen"}, "needs a fault"),
        (experiment(stack="direct", traffic="probe"), "no definition under stack"),
        (experiment(fault={**PARTITION, "hold_seconds": 601}), "hold_seconds"),
        (experiment(fault={**PARTITION, "hold_seconds": 14}), "hold_seconds"),
        (experiment(fault={**PARTITION, "kind": "reboot"}), "kind"),
        (experiment(fault={**PARTITION, "node": "cloud"}), "not an edge node"),
    ],
)
def test_an_experiment_a_run_cannot_measure_is_refused(tmp_path: Path, content: dict, message: str) -> None:
    (tmp_path / "unit.yaml").write_text(yaml.safe_dump(content))

    with pytest.raises(ValueError, match=message):
        read_experiment(tmp_path / "unit.yaml", TOPOLOGY)
