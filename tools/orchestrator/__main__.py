from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import asdict
from pathlib import Path

from .drivers import CommandFailed
from .plan import PlanError, load_plan
from .runner import ExperimentRunner, utc_now
from .wiring import WiringError, load_environment, record_as_json


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orchestrator")
    parser.add_argument("command", choices=("run", "plan"))
    parser.add_argument("experiment", type=Path)
    parser.add_argument("--environment", default=None)
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--log-directory", type=Path, default=None)
    arguments = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    try:
        plan = load_plan(arguments.experiment)
    except (PlanError, OSError) as error:
        print(error, file=sys.stderr)
        return 1

    environment_name = arguments.environment or plan.environment
    run_id = arguments.run_id or f"{plan.name}-{utc_now().strftime('%Y%m%dT%H%M%SZ')}"

    if arguments.command == "plan":
        print(f"{plan.name} on {environment_name} as {run_id}: {plan.total_seconds}s")
        return 0

    repository_root = arguments.repository_root.resolve()
    log_directory = arguments.log_directory or repository_root / "results" / run_id

    try:
        environment = load_environment(repository_root, environment_name)
        record = ExperimentRunner(
            impairment_driver=environment.netem_driver(),
            traffic_driver=environment.traffic_driver(run_id),
            data_interface_of=environment.data_interface_of,
            sleep=_sleep,
            now=utc_now,
        ).run(plan, str(log_directory))
    except (WiringError, CommandFailed) as error:
        print(error, file=sys.stderr)
        return 1

    manifest = log_directory / "run.json"
    manifest.write_text(record_as_json(asdict(record) | {"run_id": run_id, "plan": plan.name}))

    print(f"wrote {manifest}")
    return 0


def _sleep(seconds: float) -> None:
    import time

    time.sleep(seconds)


if __name__ == "__main__":
    raise SystemExit(main())
