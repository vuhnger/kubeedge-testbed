from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from testbed.installation import (
    IMAGE_STORE_LABEL,
    ContainerImage,
    InventoryError,
    NodeInventory,
    as_json,
)

from .destination import emptied_for_figures
from .formatting import BYTES_IN_A_MEBIBYTE
from .style import BarGroup, blank_axes, caption, grouped_bars, rows_by_largest_value, save
from .units import MEBIBYTES

FIGURE_HEIGHT_PER_ROW_INCHES = 0.46
FIGURE_HEIGHT_PER_BAR_INCHES = 0.17
FIGURE_BASE_HEIGHT_INCHES = 1.7
HELD_IN_MEMORY_SUFFIX = " (in RAM)"

WHAT_A_MEMORY_BACKED_PATH_MEANS = (
    "Paths marked as held in RAM live under a tmpfs mount, because OpenWrt links /var to /tmp. "
    "They occupy memory rather than disk, they do not survive a reboot, and they are already "
    "counted in the memory figures without being named there."
)

WHY_THE_IMAGE_STORE_GROWS = (
    "Every build that has ever run on a node leaves its own image behind, and nothing collects "
    "them, so the store measures build history rather than the size of the workload in use."
)

WHY_THE_STORE_EXCEEDS_THE_IMAGES = (
    "These sizes are the compressed content containerd downloaded. The store also keeps every "
    "layer unpacked so a container can run from it, so the space the store occupies is larger "
    "than the sum of the image sizes and the two numbers are not meant to agree."
)


@dataclass(frozen=True)
class Repository:
    name: str
    tag_count: int
    unique_bytes: int

    @property
    def bytes_per_tag(self) -> float:
        return self.unique_bytes / self.tag_count


def repositories_on(inventory: NodeInventory) -> tuple[Repository, ...]:
    tags_by_repository: dict[str, dict[str, int]] = {}
    for image in inventory.tagged_images:
        tags_by_repository.setdefault(_repository_of(image), {})[image.digest] = image.size_bytes

    counted = [
        Repository(name=name, tag_count=len(sizes), unique_bytes=sum(sizes.values()))
        for name, sizes in tags_by_repository.items()
    ]
    return tuple(sorted(counted, key=lambda repository: repository.unique_bytes, reverse=True))


def _repository_of(image: ContainerImage) -> str:
    reference, _, _ = image.reference.rpartition(":")
    return reference or image.reference


def write_installation_report(
    inventories: Sequence[NodeInventory], destination_directory: Path
) -> list[Path]:
    if not inventories:
        raise InventoryError("no node inventory was collected, so there is nothing to report")

    emptied_for_figures(destination_directory)
    described = destination_directory / "inventory.json"
    reported = destination_directory / "installation.md"
    described.write_text(as_json(inventories))
    reported.write_text(as_markdown(inventories))

    return [
        described,
        reported,
        save(storage_per_component(inventories), destination_directory / "storage-per-component.png"),
        save(image_store_contents(inventories), destination_directory / "image-store-contents.png"),
    ]


def storage_per_component(inventories: Sequence[NodeInventory]):
    return _grouped_figure(
        inventories,
        _labelled_components_of,
        title="Space occupied on an edge node",
        explanation=f"{WHAT_A_MEMORY_BACKED_PATH_MEANS} {_filesystem_clause(inventories)}",
    )


def image_store_contents(inventories: Sequence[NodeInventory]):
    return _grouped_figure(
        inventories,
        _labelled_repositories_of,
        title="Space held by every retained image tag",
        explanation=f"{WHY_THE_IMAGE_STORE_GROWS} {_retention_clause(inventories)}",
    )


def _grouped_figure(
    inventories: Sequence[NodeInventory],
    labelled_bytes_of: Callable[[NodeInventory], Iterable[tuple[str, int]]],
    title: str,
    explanation: str,
):
    rows = rows_by_largest_value(pair for inventory in inventories for pair in labelled_bytes_of(inventory))
    figure, axes = blank_axes(height_inches=_height_for(rows, inventories))
    groups = [
        BarGroup(
            label=inventory.node,
            values=[_mebibytes_in_row(labelled_bytes_of(inventory), row) for row in rows],
        )
        for inventory in inventories
    ]
    grouped_bars(axes, rows, groups, MEBIBYTES)
    _legend(axes, inventories)
    axes.set_title(f"{title} in {_environment_of(inventories)}")
    caption(figure, explanation)
    return figure


def _environment_of(inventories: Sequence[NodeInventory]) -> str:
    named = sorted({inventory.environment for inventory in inventories})
    return ", ".join(named)


def _height_for(rows: Sequence[str], inventories: Sequence[NodeInventory]) -> float:
    per_row = max(FIGURE_HEIGHT_PER_ROW_INCHES, FIGURE_HEIGHT_PER_BAR_INCHES * len(inventories))
    return FIGURE_BASE_HEIGHT_INCHES + per_row * len(rows)


def _legend(axes, inventories: Sequence[NodeInventory]) -> None:
    axes.legend(
        [inventory.node for inventory in inventories],
        loc="lower right",
        frameon=False,
        fontsize=8.5,
    )


def _labelled_components_of(inventory: NodeInventory) -> Iterator[tuple[str, int]]:
    for component in inventory.components:
        if component.is_installed:
            row = _component_row(component.label, component.costs_memory_rather_than_disk)
            yield row, component.size_bytes or 0


def _component_row(label: str, held_in_memory: bool) -> str:
    return f"{label}{HELD_IN_MEMORY_SUFFIX}" if held_in_memory else label


def _labelled_repositories_of(inventory: NodeInventory) -> Iterator[tuple[str, int]]:
    for repository in repositories_on(inventory):
        yield repository.name, repository.unique_bytes


def _mebibytes_in_row(labelled_bytes: Iterable[tuple[str, int]], row: str) -> float:
    for label, byte_count in labelled_bytes:
        if label == row:
            return _mebibytes(byte_count)
    return 0.0


def _filesystem_clause(inventories: Sequence[NodeInventory]) -> str:
    described = [
        f"{filesystem.mount_point} is {filesystem.kind} and holds "
        f"{_mebibytes(filesystem.used_bytes):.0f} of {_mebibytes(filesystem.total_bytes):.0f} MiB"
        for filesystem in inventories[0].filesystems
    ]
    return f"On {inventories[0].node}, {', '.join(described)}."


def _retention_clause(inventories: Sequence[NodeInventory]) -> str:
    retained = [
        f"{repository.tag_count} tags of {repository.name.rsplit('/', 1)[-1]} "
        f"at {_mebibytes(repository.bytes_per_tag):.1f} MiB each"
        for repository in repositories_on(inventories[0])
        if repository.tag_count > 1
    ]
    if not retained:
        return f"{inventories[0].node} retains one tag per repository."
    return f"{inventories[0].node} retains {', and '.join(retained)}."


def as_markdown(inventories: Sequence[NodeInventory]) -> str:
    if not inventories:
        raise InventoryError("no node inventory was collected, so there is nothing to report")
    heading = f"# Installation footprint in {_environment_of(inventories)}"
    sections = [heading, "", "## Filesystems", "", _filesystem_table(inventories)]
    sections += ["", "## Components", "", _component_table(inventories)]
    sections += ["", WHAT_A_MEMORY_BACKED_PATH_MEANS, "", "## Container images", ""]
    sections += [_repository_table(inventories), "", WHY_THE_IMAGE_STORE_GROWS, ""]
    sections += [_store_reconciliation(inventories), "", WHY_THE_STORE_EXCEEDS_THE_IMAGES, ""]
    return "\n".join(sections)


def _filesystem_table(inventories: Sequence[NodeInventory]) -> str:
    rows = [
        f"| {inventory.node} | {filesystem.mount_point} | {filesystem.kind} | "
        f"{_mebibytes(filesystem.used_bytes):.1f} | {_mebibytes(filesystem.total_bytes):.1f} |"
        for inventory in inventories
        for filesystem in inventory.filesystems
    ]
    return _table(("node", "mount point", "kind", "used MiB", "total MiB"), rows)


def _component_table(inventories: Sequence[NodeInventory]) -> str:
    rows = [
        f"| {inventory.node} | {component.label} | {component.declared_path} | "
        f"{_size(component.size_bytes)} | {_backing(component)} |"
        for inventory in inventories
        for component in inventory.components
    ]
    return _table(("node", "component", "path", "MiB", "backed by"), rows)


def _repository_table(inventories: Sequence[NodeInventory]) -> str:
    rows = [
        f"| {inventory.node} | {repository.name} | {repository.tag_count} | "
        f"{_mebibytes(repository.bytes_per_tag):.1f} | {_mebibytes(repository.unique_bytes):.1f} |"
        for inventory in inventories
        for repository in repositories_on(inventory)
    ]
    return _table(("node", "repository", "tags retained", "MiB per tag", "MiB retained"), rows)


def _store_reconciliation(inventories: Sequence[NodeInventory]) -> str:
    rows = []
    for inventory in inventories:
        store = _image_store_of(inventory)
        occupied = "not measured" if store is None else f"{_mebibytes(store):.1f}"
        rows.append(f"| {inventory.node} | {_mebibytes(inventory.unique_image_bytes):.1f} | {occupied} |")
    return _table(("node", "MiB downloaded", "MiB the store occupies"), rows)


def _image_store_of(inventory: NodeInventory) -> int | None:
    for component in inventory.components:
        if component.label == IMAGE_STORE_LABEL:
            return component.size_bytes
    return None


def _table(headers: Sequence[str], rows: Sequence[str]) -> str:
    alignment = " | ".join(["---"] * len(headers))
    return "\n".join([f"| {' | '.join(headers)} |", f"| {alignment} |", *rows])


def _size(size_bytes: int | None) -> str:
    return "not installed" if size_bytes is None else f"{_mebibytes(size_bytes):.1f}"


def _backing(component) -> str:
    if component.filesystem is None:
        return "n/a"
    return "memory" if component.costs_memory_rather_than_disk else "disk"


def _mebibytes(byte_count: float) -> float:
    return byte_count / BYTES_IN_A_MEBIBYTE
