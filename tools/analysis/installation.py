from __future__ import annotations

from collections.abc import Sequence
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
from .style import (
    SERIES_COLOURS,
    blank_axes,
    caption,
    hide_the_value_axis,
    label_bar_ends,
    save,
)
from .units import MEBIBYTES

FIGURE_HEIGHT_PER_ROW_INCHES = 0.46
FIGURE_HEIGHT_PER_BAR_INCHES = 0.17
FIGURE_BASE_HEIGHT_INCHES = 1.7
BAR_SPAN = 0.8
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
    rows = _component_rows_across(inventories)
    figure, axes = blank_axes(height_inches=_height_for(rows, inventories))
    _grouped_bars(axes, inventories, rows, _component_mebibytes)

    axes.set_yticks(range(len(rows)))
    axes.set_yticklabels(rows, fontsize=9)
    axes.invert_yaxis()
    axes.set_title(f"Space occupied on an edge node in {_environment_of(inventories)}")
    caption(figure, f"{WHAT_A_MEMORY_BACKED_PATH_MEANS} {_filesystem_clause(inventories)}")
    return figure


def image_store_contents(inventories: Sequence[NodeInventory]):
    rows = _repository_rows_across(inventories)
    figure, axes = blank_axes(height_inches=_height_for(rows, inventories))
    _grouped_bars(axes, inventories, rows, _repository_mebibytes)

    axes.set_yticks(range(len(rows)))
    axes.set_yticklabels(rows, fontsize=9)
    axes.invert_yaxis()
    axes.set_title(f"Space held by every retained image tag in {_environment_of(inventories)}")
    caption(figure, f"{WHY_THE_IMAGE_STORE_GROWS} {_retention_clause(inventories)}")
    return figure


def _environment_of(inventories: Sequence[NodeInventory]) -> str:
    named = sorted({inventory.environment for inventory in inventories})
    return ", ".join(named)


def _height_for(rows: Sequence[str], inventories: Sequence[NodeInventory]) -> float:
    per_row = max(FIGURE_HEIGHT_PER_ROW_INCHES, FIGURE_HEIGHT_PER_BAR_INCHES * len(inventories))
    return FIGURE_BASE_HEIGHT_INCHES + per_row * len(rows)


def _grouped_bars(axes, inventories: Sequence[NodeInventory], rows: Sequence[str], value_of) -> None:
    colours = SERIES_COLOURS
    bar_height = BAR_SPAN / len(inventories)

    for position, inventory in enumerate(inventories):
        centred = (position - (len(inventories) - 1) / 2) * bar_height
        offsets = [index + centred for index in range(len(rows))]
        measured = [value_of(inventory, row) for row in rows]
        axes.barh(
            offsets,
            measured,
            height=bar_height,
            color=colours[position % len(colours)],
            linewidth=0,
        )
        label_bar_ends(axes, offsets, measured, MEBIBYTES)

    axes.legend(
        [inventory.node for inventory in inventories],
        loc="lower right",
        frameon=False,
        fontsize=8.5,
    )
    hide_the_value_axis(axes)


def _component_rows_across(inventories: Sequence[NodeInventory]) -> list[str]:
    largest: dict[str, int] = {}
    for inventory in inventories:
        for component in inventory.components:
            if not component.is_installed:
                continue
            row = _component_row(component.label, component.costs_memory_rather_than_disk)
            largest[row] = max(largest.get(row, 0), component.size_bytes or 0)
    return sorted(largest, key=lambda row: largest[row], reverse=True)


def _component_row(label: str, held_in_memory: bool) -> str:
    return f"{label}{HELD_IN_MEMORY_SUFFIX}" if held_in_memory else label


def _component_mebibytes(inventory: NodeInventory, row: str) -> float:
    for component in inventory.components:
        if not component.is_installed:
            continue
        if _component_row(component.label, component.costs_memory_rather_than_disk) == row:
            return _mebibytes(component.size_bytes or 0)
    return 0.0


def _repository_rows_across(inventories: Sequence[NodeInventory]) -> list[str]:
    largest: dict[str, int] = {}
    for inventory in inventories:
        for repository in repositories_on(inventory):
            largest[repository.name] = max(largest.get(repository.name, 0), repository.unique_bytes)
    return sorted(largest, key=lambda name: largest[name], reverse=True)


def _repository_mebibytes(inventory: NodeInventory, name: str) -> float:
    for repository in repositories_on(inventory):
        if repository.name == name:
            return _mebibytes(repository.unique_bytes)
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
