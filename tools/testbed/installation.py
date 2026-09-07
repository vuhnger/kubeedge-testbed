from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass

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


def as_json(inventories: Sequence[NodeInventory]) -> str:
    return json.dumps([asdict(inventory) for inventory in inventories], indent=2, sort_keys=True)
