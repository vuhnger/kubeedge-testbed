from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

MEMORY_BACKED_FILESYSTEMS = frozenset({"tmpfs", "ramfs"})
KILOBYTES_TO_BYTES = 1024
CONTENT_ADDRESSED_REFERENCE_MARKERS = ("sha256:", "@sha256:")
BYTES_PER_IMAGE_SIZE_UNIT = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}
FIELDS_IN_A_DISK_FREE_LINE = 6
FIELDS_IN_A_MOUNT_LINE = 3
FIELDS_IN_AN_IMAGE_LINE = 5
FIELDS_IN_A_DISK_USAGE_LINE = 2

IMAGE_STORE_LABEL = "container image store"

DISK_FREE_COMMAND = "df -k"
MOUNTS_COMMAND = "cat /proc/mounts"
IMAGE_LIST_COMMAND = "ctr -n k8s.io images list"


class InventoryError(RuntimeError):
    pass


@dataclass(frozen=True)
class Component:
    label: str
    path: str


INSTALLED_COMPONENTS: tuple[Component, ...] = (
    Component("edgecore", "/usr/local/bin/edgecore"),
    Component("keadm", "/usr/local/bin/keadm"),
    Component("KubeEdge configuration", "/etc/kubeedge"),
    Component("KubeEdge state", "/var/lib/kubeedge"),
    Component(IMAGE_STORE_LABEL, "/var/lib/containerd"),
    Component("container logs", "/var/log"),
    Component("measurement spool", "/srv/testbed"),
)


@dataclass(frozen=True)
class Filesystem:
    mount_point: str
    kind: str
    total_bytes: int
    used_bytes: int

    @property
    def is_memory_backed(self) -> bool:
        return self.kind in MEMORY_BACKED_FILESYSTEMS


@dataclass(frozen=True)
class ComponentUsage:
    label: str
    declared_path: str
    resolved_path: str | None
    size_bytes: int | None
    filesystem: Filesystem | None

    @property
    def is_installed(self) -> bool:
        return self.size_bytes is not None

    @property
    def costs_memory_rather_than_disk(self) -> bool:
        return self.filesystem is not None and self.filesystem.is_memory_backed


@dataclass(frozen=True)
class ContainerImage:
    reference: str
    digest: str
    size_bytes: int

    @property
    def is_named_by_a_tag(self) -> bool:
        return not any(marker in self.reference for marker in CONTENT_ADDRESSED_REFERENCE_MARKERS)


@dataclass(frozen=True)
class NodeInventory:
    environment: str
    node: str
    filesystems: tuple[Filesystem, ...]
    components: tuple[ComponentUsage, ...]
    images: tuple[ContainerImage, ...]

    @property
    def tagged_images(self) -> tuple[ContainerImage, ...]:
        return tuple(image for image in self.images if image.is_named_by_a_tag)

    @property
    def unique_image_bytes(self) -> int:
        return sum({image.digest: image.size_bytes for image in self.images}.values())

    def filesystem_at(self, mount_point: str) -> Filesystem | None:
        for filesystem in self.filesystems:
            if filesystem.mount_point == mount_point:
                return filesystem
        return None


def as_json(inventories: Sequence[NodeInventory]) -> str:
    return json.dumps([asdict(inventory) for inventory in inventories], indent=2, sort_keys=True)


def read_inventories(source: Path) -> tuple[NodeInventory, ...]:
    try:
        recorded = json.loads(source.read_text())
    except (OSError, ValueError) as error:
        raise InventoryError(f"cannot read the inventory at {source}: {error}") from error

    if not isinstance(recorded, list) or not recorded:
        raise InventoryError(f"{source} holds no node inventory")
    return tuple(_inventory_from(entry) for entry in recorded)


def _inventory_from(entry: dict) -> NodeInventory:
    try:
        filesystems = tuple(Filesystem(**values) for values in entry["filesystems"])
        return NodeInventory(
            environment=entry["environment"],
            node=entry["node"],
            filesystems=filesystems,
            components=tuple(_component_from(values, filesystems) for values in entry["components"]),
            images=tuple(ContainerImage(**values) for values in entry["images"]),
        )
    except (KeyError, TypeError) as error:
        raise InventoryError(f"an inventory entry is missing {error}") from error


def _component_from(values: dict, filesystems: Sequence[Filesystem]) -> ComponentUsage:
    declared = values["filesystem"]
    holding = None if declared is None else _matching(filesystems, declared["mount_point"])
    return ComponentUsage(
        label=values["label"],
        declared_path=values["declared_path"],
        resolved_path=values["resolved_path"],
        size_bytes=values["size_bytes"],
        filesystem=holding,
    )


def _matching(filesystems: Sequence[Filesystem], mount_point: str) -> Filesystem:
    for filesystem in filesystems:
        if filesystem.mount_point == mount_point:
            return filesystem
    raise InventoryError(f"a component names the mount point {mount_point}, which is not recorded")
