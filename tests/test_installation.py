from __future__ import annotations

import json
from pathlib import Path

import pytest
from analysis.installation import (
    as_markdown,
    repositories_on,
    storage_per_component,
    write_installation_report,
)
from orchestrator.drivers import CommandFailed
from orchestrator.inventory import collect_inventory
from testbed.installation import Component, InventoryError, as_json, read_inventories

MOUNTS = """/dev/root / ext4 rw,relatime 0 0
tmpfs /tmp tmpfs rw,nosuid,nodev 0 0
tmpfs /tmp/lib/kubelet/pods/abc/volumes/kube-api-access-xyz tmpfs rw,nosuid 0 0
proc /proc proc rw,nosuid 0 0
"""

DISK_FREE = """Filesystem           1K-blocks      Used Available Use% Mounted on
/dev/root              2028392    417896   1594112  21% /
tmpfs                  1020212    487752    532460  48% /tmp
tmpfs                    262144         0    262144   0% /tmp/lib/kubelet/pods/abc/volumes/kube-api-access-xyz
"""

IMAGES = """REF TYPE DIGEST SIZE PLATFORMS LABELS
ghcr.io/vuhnger/mgen:sha-aaa application/vnd.oci.image.index.v1+json sha256:1 33.6 MiB linux/amd64 -
ghcr.io/vuhnger/mgen:sha-bbb application/vnd.oci.image.index.v1+json sha256:2 33.6 MiB linux/amd64 -
registry.k8s.io/pause:3.10.1 application/vnd.oci.image.index.v1+json sha256:3 312.9 KiB linux/amd64 -
sha256:1 application/vnd.oci.image.index.v1+json sha256:1 33.6 MiB linux/amd64 -
ghcr.io/vuhnger/mgen@sha256:1 application/vnd.oci.image.index.v1+json sha256:1 33.6 MiB linux/amd64 -
"""

COMPONENTS = (
    Component("KubeEdge state", "/var/lib/kubeedge"),
    Component("edgecore", "/usr/local/bin/edgecore"),
    Component("something nobody installed", "/opt/absent"),
)

DISK_USAGE_BY_PATH = {
    "/var/lib/kubeedge": "580\t/tmp/lib/kubeedge\n",
    "/usr/local/bin/edgecore": "98554\t/usr/local/bin/edgecore\n",
}


def reading_a_node(node: str, command: str) -> str:
    if command.startswith("cat /proc/mounts"):
        return MOUNTS
    if command.startswith("df"):
        return DISK_FREE
    if command.startswith("ctr"):
        return IMAGES
    for path, measured in DISK_USAGE_BY_PATH.items():
        if path in command:
            return measured
    return "absent: /opt/absent\n"


def an_inventory():
    return collect_inventory("staging", "staging-edge-1", reading_a_node, COMPONENTS)


def test_a_path_under_a_tmpfs_mount_is_reported_as_costing_memory() -> None:
    state = _component_named(an_inventory(), "KubeEdge state")

    assert state.costs_memory_rather_than_disk, (
        "OpenWrt links /var to /tmp, so anything the installer puts under /var occupies RAM; "
        "adding it to the disk total would count two different resources as one"
    )
    assert state.resolved_path == "/tmp/lib/kubeedge"


def test_a_path_on_the_root_filesystem_is_reported_as_costing_disk() -> None:
    binary = _component_named(an_inventory(), "edgecore")

    assert binary.is_installed
    assert not binary.costs_memory_rather_than_disk


def test_a_component_that_is_not_installed_is_absent_rather_than_zero() -> None:
    missing = _component_named(an_inventory(), "something nobody installed")

    assert not missing.is_installed
    assert missing.size_bytes is None, (
        "reporting an uninstalled component as zero bytes reads as a measurement of nothing, "
        "which is a different claim from having failed to measure it"
    )


def test_a_broken_connection_is_not_mistaken_for_an_absent_path() -> None:
    def the_transport_dies(node: str, command: str) -> str:
        if "du -sk" in command:
            raise CommandFailed("ssh died", exit_code=255)
        return reading_a_node(node, command)

    with pytest.raises(CommandFailed):
        collect_inventory("staging", "staging-edge-1", the_transport_dies, COMPONENTS)


def test_a_du_that_stumbled_on_a_vanishing_file_still_reports_its_total() -> None:
    def du_survives_a_pull_in_progress(node: str, command: str) -> str:
        if "/var/lib/kubeedge" in command:
            return "du: ./ingest/tmp123: No such file or directory\n580\t/tmp/lib/kubeedge\n"
        return reading_a_node(node, command)

    state = _component_named(
        collect_inventory("staging", "staging-edge-1", du_survives_a_pull_in_progress, COMPONENTS),
        "KubeEdge state",
    )

    assert state.size_bytes == 580 * 1024, (
        "du exits 1 when a file vanishes mid-traversal but still prints a valid total; "
        "discarding it reports an installed component as not installed"
    )


def test_a_du_answer_with_no_total_is_refused_rather_than_read_as_absent() -> None:
    def du_answers_gibberish(node: str, command: str) -> str:
        if "/var/lib/kubeedge" in command:
            return "sh: du: not found\n"
        return reading_a_node(node, command)

    with pytest.raises(InventoryError, match="/var/lib/kubeedge"):
        collect_inventory("staging", "staging-edge-1", du_answers_gibberish, COMPONENTS)


def test_repeated_tags_of_one_image_are_counted_once_each_and_named_as_retained() -> None:
    repositories = repositories_on(an_inventory())
    mgen = next(repository for repository in repositories if repository.name.endswith("mgen"))

    assert mgen.tag_count == 2
    assert mgen.unique_bytes == pytest.approx(2 * 33.6 * 1024**2, rel=0.01)


def test_a_digest_reference_is_not_counted_as_a_second_image() -> None:
    inventory = an_inventory()

    references = [image.reference for image in inventory.tagged_images]
    assert "sha256:1" not in references
    assert inventory.unique_image_bytes < sum(image.size_bytes for image in inventory.images), (
        "containerd lists the same content under both its tag and its digest, so summing every "
        "row double counts every tagged image"
    )


def test_an_inventory_survives_being_written_and_read_back(tmp_path: Path) -> None:
    inventories = [an_inventory()]
    recorded = tmp_path / "inventory.json"
    recorded.write_text(as_json(inventories))

    assert read_inventories(recorded) == tuple(inventories)


def test_an_unreadable_inventory_is_refused_rather_than_reported_as_empty(tmp_path: Path) -> None:
    empty = tmp_path / "inventory.json"
    empty.write_text(json.dumps([]))

    with pytest.raises(InventoryError):
        read_inventories(empty)


def test_the_report_says_which_paths_cost_memory_rather_than_disk() -> None:
    report = as_markdown([an_inventory()])

    assert "memory" in report
    assert "tmpfs" in report
    assert "/tmp" in report


def test_every_installation_figure_is_written(tmp_path: Path) -> None:
    written = write_installation_report([an_inventory()], tmp_path)

    assert written
    for figure in written:
        assert figure.stat().st_size > 0


def test_regenerating_leaves_no_figure_from_the_environment_measured_before(tmp_path: Path) -> None:
    stale = tmp_path / "staging-storage-per-component.png"
    stale.write_bytes(b"an older environment")

    written = write_installation_report([an_inventory()], tmp_path)

    assert not stale.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(path.name for path in written)


def test_a_destination_holding_something_we_did_not_write_is_refused(tmp_path: Path) -> None:
    from analysis.destination import DestinationRefused

    (tmp_path / "measurements.ndjson").write_text("a run nobody else has")

    with pytest.raises(DestinationRefused, match=r"measurements\.ndjson"):
        write_installation_report([an_inventory()], tmp_path)

    assert (tmp_path / "measurements.ndjson").exists()


def test_only_the_filesystems_the_installation_lives_on_are_reported() -> None:
    inventory = an_inventory()

    mount_points = [filesystem.mount_point for filesystem in inventory.filesystems]
    assert mount_points == ["/", "/tmp"], (
        "kubelet mounts a tmpfs per pod and containerd one per sandbox, so reporting every df row "
        "buries the two filesystems the installation actually occupies under dozens of empty ones"
    )


def test_a_digest_reference_is_not_counted_as_a_second_repository() -> None:
    names = [repository.name for repository in repositories_on(an_inventory())]

    assert names == sorted(set(names))
    assert not any("@sha256" in name for name in names), (
        "containerd lists a pulled image under both its tag and its digest reference, so counting "
        "both doubles every repository and doubles the total the store is said to hold"
    )


def test_every_rendering_names_the_environment_the_numbers_came_from() -> None:
    report = as_markdown([an_inventory()])

    assert "staging" in report.splitlines()[0], (
        "staging and exp run the same manifests on different hardware, so a footprint table "
        "without an environment invites reading one environment's numbers as the other's"
    )
    assert "staging" in storage_per_component([an_inventory()]).axes[0].get_title(loc="left")


def _component_named(inventory, label: str):
    return next(component for component in inventory.components if component.label == label)
