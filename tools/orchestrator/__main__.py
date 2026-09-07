from __future__ import annotations

import argparse
import functools
import logging
import sys
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from .cluster import ArmMismatch
from .drivers import CommandFailed
from .plan import PlanError, load_plan
from .runner import ExperimentRunner, MeasuredTestbed, utc_now
from .wiring import WiringError, load_environment, record_as_json

INVENTORY_TIMEOUT_SECONDS = 300


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    return arguments.handler(arguments)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="orchestrator")
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="command", required=True)

    for name, handler, describe in COMMANDS:
        command = commands.add_parser(name)
        describe(command)
        command.set_defaults(handler=handler)

    return parser


def _experiment_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("experiment", type=Path)
    command.add_argument("--environment", default=None)
    command.add_argument("--run-id", default=None)
    command.add_argument("--log-directory", type=Path, default=None)


def _results_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("results_directory", type=Path)


def _run_id_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("run_id")
    command.add_argument("--output", type=Path, default=None)
    command.add_argument("--protocol", default=None)


def _figure_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("run_id")
    command.add_argument("--into", type=Path, required=True)
    command.add_argument("--protocol", default=None)


def _no_arguments(command: argparse.ArgumentParser) -> None:
    return None


def _inventory_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("--environment", required=True)
    command.add_argument("--into", type=Path, required=True)


def _run(arguments: argparse.Namespace) -> int:
    repository_root = arguments.repository_root.resolve()
    try:
        plan = load_plan(arguments.experiment)
    except (PlanError, OSError) as error:
        return _report(error)

    environment_name = arguments.environment or plan.environment
    run_id = arguments.run_id or f"{plan.name}-{utc_now().strftime('%Y%m%dT%H%M%SZ')}"
    log_directory = arguments.log_directory or repository_root / "results" / run_id

    try:
        environment = load_environment(repository_root, environment_name)
        testbed = MeasuredTestbed(
            disruptor_by_cycle_kind=environment.disruptors(now=utc_now, sleep=time.sleep),
            traffic_driver=environment.traffic_driver(plan.traffic, run_id),
            node_metrics_collector=environment.node_metrics_collector(),
            cluster_state=environment.cluster_state_probe(),
        )
        record = ExperimentRunner(testbed, sleep=time.sleep, now=utc_now).run(plan, str(log_directory))
    except (WiringError, CommandFailed, ArmMismatch) as error:
        return _report(error)

    manifest = log_directory / "run.json"
    manifest.write_text(record_as_json(asdict(record) | {"run_id": run_id, "plan": plan.name}))
    sys.stdout.write(f"wrote {manifest}\n")
    return 0


def _describe_plan(arguments: argparse.Namespace) -> int:
    try:
        plan = load_plan(arguments.experiment)
    except (PlanError, OSError) as error:
        return _report(error)

    environment_name = arguments.environment or plan.environment
    sys.stdout.write(f"{plan.name} on {environment_name}: {plan.total_seconds}s\n")
    return 0


def _apply_schema(arguments: argparse.Namespace) -> int:
    from .database import Connection, DatabaseError, cursor_for
    from .store import apply_schema

    try:
        with cursor_for(Connection.from_environment()) as cursor:
            apply_schema(cursor, arguments.repository_root.resolve())
    except DatabaseError as error:
        return _report(error)

    sys.stdout.write("schema applied\n")
    return 0


def _ingest(arguments: argparse.Namespace) -> int:
    from .database import Connection, DatabaseError, cursor_for
    from .store import StoreError, store_run

    try:
        with cursor_for(Connection.from_environment()) as cursor:
            run_id = store_run(cursor, arguments.results_directory)
    except (DatabaseError, StoreError) as error:
        return _report(error)

    sys.stdout.write(f"stored {run_id}\n")
    return 0


def _analyse(arguments: argparse.Namespace) -> int:
    from analysis import analyse, as_markdown, read_run
    from analysis.queries import MixedProtocols, UnknownRun

    from .database import Connection, DatabaseError, cursor_for

    try:
        with cursor_for(Connection.from_environment()) as cursor:
            report = as_markdown(analyse(read_run(cursor, arguments.run_id, arguments.protocol)))
    except (DatabaseError, UnknownRun, MixedProtocols) as error:
        return _report(error)

    if arguments.output is None:
        sys.stdout.write(report)
        return 0

    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(report)
    sys.stdout.write(f"wrote {arguments.output}\n")
    return 0


def _figures(arguments: argparse.Namespace) -> int:
    from analysis import analyse, read_run
    from analysis.figures import write_figures
    from analysis.queries import MixedProtocols, UnknownRun

    from .database import Connection, DatabaseError, cursor_for

    try:
        with cursor_for(Connection.from_environment()) as cursor:
            analysis = analyse(read_run(cursor, arguments.run_id, arguments.protocol))
    except (DatabaseError, UnknownRun, MixedProtocols) as error:
        return _report(error)

    for written in write_figures(analysis, arguments.into.expanduser()):
        sys.stdout.write(f"wrote {written}\n")
    return 0


def _inventory(arguments: argparse.Namespace) -> int:
    from analysis.installation import write_installation_report
    from testbed.installation import InventoryError

    from .inventory import collect_inventory

    try:
        environment = load_environment(arguments.repository_root.resolve(), arguments.environment)
        shell = environment.remote_shell()
        read = functools.partial(_read_for_the_inventory, shell)
        inventories = [collect_inventory(environment.name, node, read) for node in environment.edge_nodes]
    except (WiringError, CommandFailed, InventoryError) as error:
        return _report(error)

    written = write_installation_report(inventories, arguments.into.expanduser())

    for path in written:
        sys.stdout.write(f"wrote {path}\n")
    return 0


def _read_for_the_inventory(shell, node: str, command: str) -> str:
    return shell.read(node, command, timeout_seconds=INVENTORY_TIMEOUT_SECONDS)


def _report(error: Exception) -> int:
    sys.stderr.write(f"{error}\n")
    return 1


Describe = Callable[[argparse.ArgumentParser], None]
Handler = Callable[[argparse.Namespace], int]

COMMANDS: tuple[tuple[str, Handler, Describe], ...] = (
    ("run", _run, _experiment_arguments),
    ("plan", _describe_plan, _experiment_arguments),
    ("schema", _apply_schema, _no_arguments),
    ("ingest", _ingest, _results_arguments),
    ("analyse", _analyse, _run_id_arguments),
    ("figures", _figures, _figure_arguments),
    ("inventory", _inventory, _inventory_arguments),
)


if __name__ == "__main__":
    raise SystemExit(main())
