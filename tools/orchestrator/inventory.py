from __future__ import annotations

from collections.abc import Callable, Sequence

from testbed.installation import (
    BYTES_PER_IMAGE_SIZE_UNIT,
    DISK_FREE_COMMAND,
    FIELDS_IN_A_DISK_FREE_LINE,
    FIELDS_IN_A_DISK_USAGE_LINE,
    FIELDS_IN_A_MOUNT_LINE,
    FIELDS_IN_AN_IMAGE_LINE,
    IMAGE_LIST_COMMAND,
    INSTALLED_COMPONENTS,
    KILOBYTES_TO_BYTES,
    MOUNTS_COMMAND,
    Component,
    ComponentUsage,
    ContainerImage,
    Filesystem,
    InventoryError,
    NodeInventory,
)

ReadFromNode = Callable[[str, str], str]

ABSENT_PATH_MARKER = "absent:"


def collect_inventory(
    environment: str,
    node: str,
    read: ReadFromNode,
    components: Sequence[Component] = INSTALLED_COMPONENTS,
) -> NodeInventory:
    mounted = _filesystems(read(node, MOUNTS_COMMAND), read(node, DISK_FREE_COMMAND))
    measured = tuple(_usage_of(node, read, component, mounted) for component in components)
    return NodeInventory(
        environment=environment,
        node=node,
        filesystems=_filesystems_holding_a_component(measured),
        components=measured,
        images=_images(read(node, IMAGE_LIST_COMMAND)),
    )


def _filesystems_holding_a_component(measured: Sequence[ComponentUsage]) -> tuple[Filesystem, ...]:
    holding = {
        component.filesystem.mount_point: component.filesystem
        for component in measured
        if component.filesystem is not None
    }
    return tuple(holding[mount_point] for mount_point in sorted(holding))


def _usage_of(
    node: str,
    read: ReadFromNode,
    component: Component,
    filesystems: Sequence[Filesystem],
) -> ComponentUsage:
    absent = ComponentUsage(
        label=component.label,
        declared_path=component.path,
        resolved_path=None,
        size_bytes=None,
        filesystem=None,
    )
    measured = read(node, _disk_usage_command(component.path))
    if measured.lstrip().startswith(ABSENT_PATH_MARKER):
        return absent

    kilobytes, resolved_path = _first_disk_usage_line(measured)
    if resolved_path is None:
        raise InventoryError(
            f"du gave no usable answer for {component.path} on {node}: {measured!r}. Treating "
            "that as an absent component would print 'not installed' over something that is"
        )
    return ComponentUsage(
        label=component.label,
        declared_path=component.path,
        resolved_path=resolved_path,
        size_bytes=kilobytes * KILOBYTES_TO_BYTES,
        filesystem=_filesystem_holding(resolved_path, filesystems),
    )


def _disk_usage_command(path: str) -> str:
    return (
        f'resolved="$(readlink -f {path})"; '
        f'if [ -e "$resolved" ]; then du -sk "$resolved" || true; '
        f'else echo "{ABSENT_PATH_MARKER} $resolved"; fi'
    )


def _first_disk_usage_line(measured: str) -> tuple[int, str | None]:
    for line in measured.splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) < FIELDS_IN_A_DISK_USAGE_LINE or not fields[0].isdigit():
            continue
        return int(fields[0]), fields[1].strip()
    return 0, None


def _filesystems(mounts: str, disk_free: str) -> tuple[Filesystem, ...]:
    kind_by_mount_point = _kind_by_mount_point(mounts)
    measured: list[Filesystem] = []
    for mount_point, total_kilobytes, used_kilobytes in _disk_free_rows(disk_free):
        kind = kind_by_mount_point.get(mount_point)
        if kind is None:
            continue
        measured.append(
            Filesystem(
                mount_point=mount_point,
                kind=kind,
                total_bytes=total_kilobytes * KILOBYTES_TO_BYTES,
                used_bytes=used_kilobytes * KILOBYTES_TO_BYTES,
            )
        )
    if not measured:
        raise InventoryError(
            "no filesystem was matched between 'df -k' and /proc/mounts, so every component would "
            "be reported without knowing whether it costs disk or memory"
        )
    return tuple(measured)


def _kind_by_mount_point(mounts: str) -> dict[str, str]:
    resolved: dict[str, str] = {}
    for line in mounts.splitlines():
        fields = line.split()
        if len(fields) < FIELDS_IN_A_MOUNT_LINE:
            continue
        resolved[fields[1]] = fields[2]
    return resolved


def _disk_free_rows(disk_free: str) -> list[tuple[str, int, int]]:
    rows: list[tuple[str, int, int]] = []
    for line in disk_free.splitlines():
        fields = line.split()
        if len(fields) < FIELDS_IN_A_DISK_FREE_LINE:
            continue
        total, used, mount_point = fields[-5], fields[-4], fields[-1]
        if not total.isdigit() or not used.isdigit():
            continue
        rows.append((mount_point, int(total), int(used)))
    return rows


def _filesystem_holding(path: str, filesystems: Sequence[Filesystem]) -> Filesystem | None:
    holding = [filesystem for filesystem in filesystems if _is_within(path, filesystem.mount_point)]
    if not holding:
        return None
    return max(holding, key=lambda filesystem: len(filesystem.mount_point))


def _is_within(path: str, mount_point: str) -> bool:
    if mount_point == "/":
        return True
    return path == mount_point or path.startswith(f"{mount_point}/")


def _images(listing: str) -> tuple[ContainerImage, ...]:
    measured: list[ContainerImage] = []
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) < FIELDS_IN_AN_IMAGE_LINE:
            continue
        size = _image_size_bytes(fields[3], fields[4])
        if size is None:
            continue
        measured.append(ContainerImage(reference=fields[0], digest=fields[2], size_bytes=size))
    return tuple(measured)


def _image_size_bytes(amount: str, unit: str) -> int | None:
    multiplier = BYTES_PER_IMAGE_SIZE_UNIT.get(unit)
    if multiplier is None:
        return None
    try:
        return int(float(amount) * multiplier)
    except ValueError:
        return None
