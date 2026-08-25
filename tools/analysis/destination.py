from __future__ import annotations

from pathlib import Path

WHAT_A_FIGURE_DIRECTORY_HOLDS = frozenset({".png", ".svg", ".md", ".json"})


class DestinationRefused(OSError):
    pass


def emptied_for_figures(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for entry in sorted(directory.iterdir()):
        _refuse_anything_we_did_not_write(directory, entry)
    for entry in sorted(directory.iterdir()):
        entry.unlink()
    return directory


def _refuse_anything_we_did_not_write(directory: Path, entry: Path) -> None:
    if entry.is_file() and entry.suffix in WHAT_A_FIGURE_DIRECTORY_HOLDS:
        return
    raise DestinationRefused(
        f"{directory} holds {entry.name}, which is not something the figures wrote, so it is not "
        "emptied. Point --into at a directory that only holds generated output, or move that entry "
        "out of the way. Regenerating without emptying leaves one environment's figures sitting "
        "next to another's, which reads as one set of results."
    )
