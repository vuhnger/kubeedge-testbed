from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from dataclasses import asdict
from pathlib import Path

from analysis.installation import write_installation_report
from analysis.metrics import analyse
from analysis.queries import MixedProtocols, UnknownRun, read_run
from analysis.report import as_markdown
from testbed.installation import InventoryError

from .cluster import ArmMismatch
from .database import DatabaseError, cursor_for_the_testbed_database
from .drivers import CommandFailed
from .inventory import collect_inventory
from .plan import PlanError, load_plan
from .runner import utc_now
from .store import StoreError, apply_schema, store_run
from .wiring import WiringError, load_environment

INVENTORY_TIMEOUT_SECONDS = 300

EXPECTED_FAILURES = (
    PlanError,
    OSError,
    WiringError,
    CommandFailed,
    ArmMismatch,
    DatabaseError,
    StoreError,
    UnknownRun,
    MixedProtocols,
    InventoryError,
)


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        return arguments.handler(arguments)
    except EXPECTED_FAILURES as error:
        sys.stderr.write(f"{error}\n")
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="orchestrator")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run")
    run.add_argument("experiment", type=Path)
    run.add_argument("--run-id", default=None)
    run.set_defaults(handler=_run)

    commands.add_parser("schema").set_defaults(handler=_apply_schema)

    ingest = commands.add_parser("ingest")
    ingest.add_argument("results_directory", type=Path)
    ingest.set_defaults(handler=_ingest)

    report = commands.add_parser("analyse")
    report.add_argument("run_id")
    report.add_argument("--output", type=Path, default=None)
    report.add_argument("--protocol", default=None)
    report.set_defaults(handler=_analyse)

    figures = commands.add_parser("figures")
    figures.add_argument("run_id")
    figures.add_argument("--into", type=Path, required=True)
    figures.add_argument("--protocol", default=None)
    figures.set_defaults(handler=_figures)

    inventory = commands.add_parser("inventory")
    inventory.add_argument("--environment", required=True)
    inventory.add_argument("--into", type=Path, required=True)
    inventory.set_defaults(handler=_inventory)

    return parser


# Loads the plan and the corresponding environment
def _run(arguments: argparse.Namespace) -> int:
    plan = load_plan(arguments.experiment)
    run_id = arguments.run_id or f"{plan.name}-{utc_now().strftime('%Y%m%dT%H%M%SZ')}"
    results_directory = Path.cwd() / "results" / run_id

    environment = load_environment(Path.cwd(), plan.environment)
    runner = environment.runner(plan, run_id, utc_now, time.sleep)
    record = runner.run(plan, str(results_directory))

    manifest = results_directory / "run.json"
    document = asdict(record) | {"run_id": run_id, "plan": plan.name}
    manifest.write_text(json.dumps(document, indent=2, sort_keys=True, default=str) + "\n")
    sys.stdout.write(f"wrote {manifest}\n")
    return 0


def _apply_schema(_arguments: argparse.Namespace) -> int:
    with cursor_for_the_testbed_database() as cursor:
        apply_schema(cursor, Path.cwd())

    sys.stdout.write("schema applied\n")
    return 0


def _ingest(arguments: argparse.Namespace) -> int:
    with cursor_for_the_testbed_database() as cursor:
        run_id = store_run(cursor, arguments.results_directory)

    sys.stdout.write(f"stored {run_id}\n")
    return 0


def _analysis_of(arguments: argparse.Namespace):
    with cursor_for_the_testbed_database() as cursor:
        return analyse(read_run(cursor, arguments.run_id, arguments.protocol))


def _analyse(arguments: argparse.Namespace) -> int:
    report = as_markdown(_analysis_of(arguments))
    if arguments.output is None:
        sys.stdout.write(report)
        return 0

    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(report)
    sys.stdout.write(f"wrote {arguments.output}\n")
    return 0


def _figures(arguments: argparse.Namespace) -> int:
    from analysis.figures import write_figures

    for written in write_figures(_analysis_of(arguments), arguments.into.expanduser()):
        sys.stdout.write(f"wrote {written}\n")
    return 0


def _inventory(arguments: argparse.Namespace) -> int:
    environment = load_environment(Path.cwd(), arguments.environment)
    shell = environment.remote_shell()
    inventories = [
        collect_inventory(
            environment.name,
            node,
            lambda node, command: shell.read(node, command, timeout_seconds=INVENTORY_TIMEOUT_SECONDS),
        )
        for node in environment.edge_nodes
    ]

    for path in write_installation_report(inventories, arguments.into.expanduser()):
        sys.stdout.write(f"wrote {path}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
