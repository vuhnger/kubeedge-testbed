from __future__ import annotations

from pathlib import Path


class DestinationRefused(OSError):
    pass


def emptied_for_figures(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    entries = sorted(directory.iterdir())
    for entry in entries:
        if not (entry.is_file() and entry.suffix in {".png", ".svg", ".md", ".json"}):
            raise DestinationRefused(
                f"{directory} holds {entry.name}, which is not something the figures wrote, so it is "
                "not emptied. Point --into at a directory that only holds generated output, or move "
                "that entry out of the way. Regenerating without emptying leaves one environment's "
                "figures sitting next to another's, which reads as one set of results."
            )
    for entry in entries:
        entry.unlink()
    return directory
