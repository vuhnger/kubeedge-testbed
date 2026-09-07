from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from .diagram import Diagram, cluster_diagram, promotion_pipeline_diagram
from .excalidraw import as_excalidraw_scene
from .promotion import PromotionError, environment_facts, promoted_by_a_workflow
from .renderers import leftover_paths, render_all
from .topology import TopologyError, load_topology
from .versions import VersionsError, load_versions

TOPOLOGY_DIRECTORY = Path("topology")
ENVIRONMENTS_NEEDED_FOR_A_PIPELINE = 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="testbed")
    parser.add_argument("command", choices=("generate", "check", "versions", "diagram"))
    parser.add_argument("--environment", action="append", dest="environments", default=None)
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    parser.add_argument("--into", type=Path, default=None)
    arguments = parser.parse_args(argv)

    repository_root = arguments.repository_root.resolve()

    if arguments.command == "versions":
        return _print_versions(repository_root)

    sources = _topology_sources(repository_root, arguments.environments)
    if not sources:
        print("no topology files found under topology/", file=sys.stderr)
        return 1

    if arguments.command == "diagram":
        return _write_diagrams(repository_root, sources, arguments.into)

    try:
        rendered = _render_every_topology(repository_root, sources)
    except TopologyError as error:
        print(f"invalid topology: {error}", file=sys.stderr)
        return 1

    if arguments.command == "generate":
        return _write_files(repository_root, rendered)
    return _report_drift(repository_root, rendered)


def _write_diagrams(repository_root: Path, sources: list[Path], into: Path | None) -> int:
    if into is None:
        print("'diagram' needs --into <directory> to write the diagrams to", file=sys.stderr)
        return 1

    destination = into.expanduser()
    destination.mkdir(parents=True, exist_ok=True)
    try:
        topologies = [load_topology(source) for source in sources]
        facts = promoted_by_a_workflow(
            [environment_facts(repository_root, topology) for topology in topologies]
        )
    except TopologyError as error:
        print(f"invalid topology: {error}", file=sys.stderr)
        return 1
    except PromotionError as error:
        print(f"cannot describe the promotion pipeline: {error}", file=sys.stderr)
        return 1

    diagrams = [cluster_diagram(topology) for topology in topologies]
    if len(facts) >= ENVIRONMENTS_NEEDED_FOR_A_PIPELINE:
        diagrams.append(promotion_pipeline_diagram(facts))
    else:
        print(
            "fewer than two of the selected environments receive images from a workflow, so no "
            "promotion pipeline was drawn; pass no --environment to get it",
            file=sys.stderr,
        )

    for diagram in diagrams:
        for written in _write_one_diagram(diagram, destination):
            print(f"wrote {written}")
    return 0


def _write_one_diagram(diagram: Diagram, destination: Path) -> list[Path]:
    scene = destination / f"{diagram.name}.excalidraw"
    scene.write_text(as_excalidraw_scene(diagram))

    from analysis.diagrams import write_diagram_png

    return [scene, write_diagram_png(diagram, destination / f"{diagram.name}.png")]


def _print_versions(repository_root: Path) -> int:
    try:
        versions = load_versions(repository_root)
    except VersionsError as error:
        print(f"invalid versions file: {error}", file=sys.stderr)
        return 1
    for name, value in versions.as_environment_variables().items():
        print(f"{name}={value}")
    return 0


def _topology_sources(repository_root: Path, environments: list[str] | None) -> list[Path]:
    directory = repository_root / TOPOLOGY_DIRECTORY
    if environments:
        return [directory / f"{environment}.yaml" for environment in environments]
    return sorted(directory.glob("*.yaml"))


@dataclass(frozen=True)
class Rendering:
    files: dict[str, str]
    leftovers: list[str]


def _render_every_topology(repository_root: Path, sources: list[Path]) -> Rendering:
    rendering = Rendering(files={}, leftovers=[])
    for source in sources:
        if not source.exists():
            raise TopologyError(f"{source}: no such topology file")
        topology = load_topology(source.relative_to(repository_root))
        rendered = render_all(topology)
        rendering.files.update(rendered)
        rendering.leftovers.extend(leftover_paths(topology, rendered))
    return rendering


def _write_files(repository_root: Path, rendering: Rendering) -> int:
    for relative_path, content in sorted(rendering.files.items()):
        target = repository_root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        print(f"wrote {relative_path}")
    for relative_path in rendering.leftovers:
        if (repository_root / relative_path).exists():
            (repository_root / relative_path).unlink()
            print(f"removed {relative_path}, which belongs to another arm")
    return 0


def _report_drift(repository_root: Path, rendering: Rendering) -> int:
    stale = [
        relative_path
        for relative_path, content in sorted(rendering.files.items())
        if not (repository_root / relative_path).exists()
        or (repository_root / relative_path).read_text() != content
    ]
    left_over = [path for path in rendering.leftovers if (repository_root / path).exists()]
    if not stale and not left_over:
        print(f"{len(rendering.files)} generated files are up to date")
        return 0
    for relative_path in stale:
        print(f"out of date: {relative_path}", file=sys.stderr)
    for relative_path in left_over:
        print(f"left over from another arm: {relative_path}", file=sys.stderr)
    print("run 'uv run testbed generate' and commit the result", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
