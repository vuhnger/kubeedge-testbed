from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .plan import ExperimentPlan, PartitionCycle
from .ports import ImpairmentDriver, Sleeper, TrafficDriver

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CycleRecord:
    repetition: int
    target_node: str
    impaired_at: datetime
    recovered_at: datetime


@dataclass
class ExperimentRecord:
    plan_name: str
    environment: str
    started_at: datetime
    finished_at: datetime | None = None
    cycles: list[CycleRecord] = field(default_factory=list)
    collected_logs: list[str] = field(default_factory=list)


class ExperimentRunner:
    def __init__(
        self,
        impairment_driver: ImpairmentDriver,
        traffic_driver: TrafficDriver,
        data_interface_of: Callable[[str], str],
        sleep: Sleeper,
        now: Callable[[], datetime],
    ) -> None:
        self._impairment_driver = impairment_driver
        self._traffic_driver = traffic_driver
        self._data_interface_of = data_interface_of
        self._sleep = sleep
        self._now = now

    def run(self, plan: ExperimentPlan, log_directory: str) -> ExperimentRecord:
        record = ExperimentRecord(
            plan_name=plan.name,
            environment=plan.environment,
            started_at=self._now(),
        )

        self._traffic_driver.start(plan.traffic.script, plan.traffic.duration_seconds)
        try:
            for repetition in range(1, plan.repetitions + 1):
                record.cycles.extend(self._run_cycles(plan.cycles, repetition))
        finally:
            self._traffic_driver.stop()
            self._restore_every_touched_node(record.cycles)

        record.collected_logs = self._traffic_driver.collect_logs(log_directory)
        record.finished_at = self._now()
        return record

    def _run_cycles(self, cycles: Sequence[PartitionCycle], repetition: int) -> list[CycleRecord]:
        completed: list[CycleRecord] = []
        for cycle in cycles:
            interface = self._data_interface_of(cycle.target_node)

            logger.info("impairing %s on %s", cycle.target_node, interface)
            self._impairment_driver.apply(cycle.target_node, interface, cycle.impairment, cycle.hold_seconds)
            impaired_at = self._now()
            self._sleep(cycle.hold_seconds)

            logger.info("restoring %s on %s", cycle.target_node, interface)
            self._impairment_driver.clear(cycle.target_node, interface)
            recovered_at = self._now()
            self._sleep(cycle.recover_seconds)

            completed.append(
                CycleRecord(
                    repetition=repetition,
                    target_node=cycle.target_node,
                    impaired_at=impaired_at,
                    recovered_at=recovered_at,
                )
            )
        return completed

    def _restore_every_touched_node(self, cycles: Sequence[CycleRecord]) -> None:
        for node_name in {cycle.target_node for cycle in cycles}:
            try:
                self._impairment_driver.clear(node_name, self._data_interface_of(node_name))
            except Exception as error:
                logger.error("could not restore %s: %s", node_name, error)


def utc_now() -> datetime:
    return datetime.now(UTC)
