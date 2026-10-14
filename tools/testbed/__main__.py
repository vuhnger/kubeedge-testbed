from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from .topology import render


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="testbed")
    parser.add_argument("command", choices=("generate", "check", "versions"))
    command = parser.parse_args(argv).command
    root = Path.cwd()

    if command == "versions":
        for section, values in yaml.safe_load((root / "versions.yaml").read_text()).items():
            for key, value in values.items():
                print(f"{section}_{key}".upper() + f"={value}")
        return 0

    files, leftovers = {}, []
    try:
        for source in sorted(Path("topology").glob("*.yaml")):
            rendered, left = render(source)
            files.update(rendered)
            leftovers += left
    except ValueError as error:
        print(f"invalid topology: {error}", file=sys.stderr)
        return 1

    leftovers = [path for path in leftovers if (root / path).exists()]
    stale = [
        path
        for path, text in files.items()
        if not (root / path).is_file() or (root / path).read_text() != text
    ]
    if command == "generate":
        for path in stale:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(files[path])
            print(f"wrote {path}")
        for path in leftovers:
            (root / path).unlink()
            print(f"removed {path}, which belongs to another arm")
        return 0
    for path in stale:
        print(f"out of date: {path}", file=sys.stderr)
    for path in leftovers:
        print(f"left over from another arm: {path}", file=sys.stderr)
    if stale or leftovers:
        print("run 'uv run testbed generate' and commit the result", file=sys.stderr)
        return 1
    print(f"{len(files)} generated files are up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
