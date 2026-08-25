from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from .plan import ExperimentPlan, PartitionCycle
from .ports import ImpairmentDriver, NodeMetricsCollector, Sleeper, TrafficDriver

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
    collected_node_metrics: list[str] = field(default_factory=list)


class TrafficNeverArrived(RuntimeError):
    pass


class SenderStopped(RuntimeError):
    pass


@dataclass
class SenderProgress:
    packets_sent: Callable[[], int]
    seen_so_far: int = 0

    def require_the_sender_to_have_moved_on(self, before_what: str) -> None:
        emitted = self.packets_sent()
        if emitted > self.seen_so_far:
            self.seen_so_far = emitted
            return
        raise SenderStopped(
            f"the sender has emitted {emitted} packets and had already emitted "
            f"{self.seen_so_far} when this run last looked, so the flow died before "
            f"{before_what}. Every phase after this point would report a delivery ratio for "
            "traffic that was never sent, which reads as a clean run rather than a broken one"
        )


@dataclass(frozen=True)
class MeasuredTestbed:
    impairment_driver: ImpairmentDriver
    traffic_driver: TrafficDriver
    node_metrics_collector: NodeMetricsCollector
    data_interface_of: Callable[[str], str]


class ExperimentRunner:
    attempts_before_giving_up_on_the_receiver = 10
    seconds_between_receiver_checks = 3

    def __init__(self, testbed: MeasuredTestbed, sleep: Sleeper, now: Callable[[], datetime]) -> None:
        self._impairment_driver = testbed.impairment_driver
        self._traffic_driver = testbed.traffic_driver
        self._node_metrics_collector = testbed.node_metrics_collector
        self._data_interface_of = testbed.data_interface_of
        self._sleep = sleep
        self._now = now

    def run(self, plan: ExperimentPlan, log_directory: str) -> ExperimentRecord:
        record = ExperimentRecord(
            plan_name=plan.name,
            environment=plan.environment,
            started_at=self._now(),
        )

        self._traffic_driver.start(plan.traffic.script, plan.traffic.duration_seconds)
        progress = SenderProgress(packets_sent=self._traffic_driver.packets_sent)
        try:
            self._require_the_traffic_to_reach_the_receiver()
            self._measure_the_undisturbed_baseline(plan.baseline_seconds)
            for repetition in range(1, plan.repetitions + 1):
                record.cycles.extend(self._run_cycles(plan.cycles, repetition, progress))
            progress.require_the_sender_to_have_moved_on("the run finished")
        finally:
            self._traffic_driver.stop()
            self._restore_every_touched_node(record.cycles)

        record.collected_logs = self._traffic_driver.collect_logs(log_directory)
        record.collected_node_metrics = self._node_metrics_collector.collect(log_directory)
        record.finished_at = self._now()
        return record

    def _run_cycles(
        self, cycles: Sequence[PartitionCycle], repetition: int, progress: SenderProgress
    ) -> list[CycleRecord]:
        completed: list[CycleRecord] = []
        for cycle in cycles:
            interface = self._data_interface_of(cycle.target_node)
            progress.require_the_sender_to_have_moved_on(
                f"repetition {repetition} could impair {cycle.target_node}"
            )

            logger.info("impairing %s on %s", cycle.target_node, interface)
            impaired_at = self._now()
            self._impairment_driver.apply(cycle.target_node, interface, cycle.impairment, cycle.hold_seconds)
            self._sleep_out_the_rest_of_the_hold(cycle.hold_seconds, impaired_at)

            logger.info("restoring %s on %s", cycle.target_node, interface)
            self._impairment_driver.clear(cycle.target_node, interface)
            recovered_at = impaired_at + timedelta(seconds=cycle.hold_seconds)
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

    def _require_the_traffic_to_reach_the_receiver(self) -> None:
        for _ in range(self.attempts_before_giving_up_on_the_receiver):
            self._sleep(self.seconds_between_receiver_checks)
            if self._this_run_is_the_one_transmitting():
                logger.info("this run's own traffic is reaching the receiver, the cycles can start")
                return
        raise TrafficNeverArrived(
            "no packet of this run's own flow reached the receiver within "
            f"{self.attempts_before_giving_up_on_the_receiver * self.seconds_between_receiver_checks}s. "
            "Either the service path is already broken, or another run is still transmitting and "
            "the measurement would belong to it rather than to this impairment"
        )

    def _this_run_is_the_one_transmitting(self) -> bool:
        if self._traffic_driver.packets_sent() == 0:
            return False
        return self._traffic_driver.packets_received() > 0

    def _measure_the_undisturbed_baseline(self, baseline_seconds: int) -> None:
        if baseline_seconds <= 0:
            return
        logger.info("holding the link undisturbed for %ss to measure a baseline", baseline_seconds)
        self._sleep(baseline_seconds)

    def _sleep_out_the_rest_of_the_hold(self, hold_seconds: int, impaired_at: datetime) -> None:
        spent_confirming = (self._now() - impaired_at).total_seconds()
        self._sleep(max(0.0, hold_seconds - spent_confirming))

    def _restore_every_touched_node(self, cycles: Sequence[CycleRecord]) -> None:
        for node_name in {cycle.target_node for cycle in cycles}:
            try:
                self._impairment_driver.clear(node_name, self._data_interface_of(node_name))
            except Exception as error:
                logger.error("could not restore %s: %s", node_name, error)


def utc_now() -> datetime:
    return datetime.now(UTC)
