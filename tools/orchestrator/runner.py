from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .cluster import require_cluster_to_match
from .plan import Cycle, ExperimentPlan, MgenTraffic, NoTraffic, Traffic
from .ports import ClusterStateProbe, Disruptor, NodeMetricsCollector, Sleeper, TrafficDriver

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CycleRecord:
    repetition: int
    kind: str
    target_node: str
    impaired_at: datetime
    recovered_at: datetime
    recovery_observed: bool


@dataclass
class ExperimentRecord:
    plan_name: str
    environment: str
    arm: str
    traffic_kind: str
    started_at: datetime
    protocol: str | None = None
    git_revision: str | None = None
    edge_image_tag: str | None = None
    finished_at: datetime | None = None
    cycles: list[CycleRecord] = field(default_factory=list)
    collected_logs: list[str] = field(default_factory=list)
    collected_node_metrics: list[str] = field(default_factory=list)


class TrafficNeverArrived(RuntimeError):
    pass


class SenderStopped(RuntimeError):
    pass


class NoDisruptorForCycleKind(RuntimeError):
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
    disruptor_by_cycle_kind: Mapping[str, Disruptor]
    traffic_driver: TrafficDriver
    node_metrics_collector: NodeMetricsCollector
    cluster_state: ClusterStateProbe


class ExperimentRunner:
    attempts_before_giving_up_on_the_receiver = 10
    seconds_between_receiver_checks = 3

    def __init__(self, testbed: MeasuredTestbed, sleep: Sleeper, now: Callable[[], datetime]) -> None:
        self._disruptor_by_cycle_kind = testbed.disruptor_by_cycle_kind
        self._traffic_driver = testbed.traffic_driver
        self._node_metrics_collector = testbed.node_metrics_collector
        self._cluster_state = testbed.cluster_state
        self._sleep = sleep
        self._now = now

    def run(self, plan: ExperimentPlan, log_directory: str) -> ExperimentRecord:
        cluster = self._cluster_state.observe()
        require_cluster_to_match(plan.name, plan.arm, cluster)
        self._require_a_disruptor_for_every_cycle_kind(plan)
        record = ExperimentRecord(
            plan_name=plan.name,
            environment=plan.environment,
            arm=plan.arm,
            traffic_kind=plan.traffic.kind,
            protocol=_protocol_of(plan.traffic),
            git_revision=cluster.deployed_revision,
            edge_image_tag=cluster.edge_image,
            started_at=self._now(),
        )

        traffic = plan.traffic
        if not isinstance(traffic, MgenTraffic):
            raise NotImplementedError(f"the runner cannot drive '{traffic.kind}' traffic yet")

        self._traffic_driver.start(traffic.script, traffic.duration_seconds)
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

    def _require_a_disruptor_for_every_cycle_kind(self, plan: ExperimentPlan) -> None:
        missing = sorted({cycle.kind for cycle in plan.cycles} - set(self._disruptor_by_cycle_kind))
        if missing:
            raise NoDisruptorForCycleKind(
                f"plan '{plan.name}' has cycles of kind {missing} and this testbed has no disruptor "
                f"for them; it knows {sorted(self._disruptor_by_cycle_kind)}. Refusing before any "
                "traffic starts, so no half-run has to be thrown away"
            )

    def _run_cycles(
        self, cycles: Sequence[Cycle], repetition: int, progress: SenderProgress
    ) -> list[CycleRecord]:
        completed: list[CycleRecord] = []
        for cycle in cycles:
            progress.require_the_sender_to_have_moved_on(
                f"repetition {repetition} could disrupt {cycle.target_node}"
            )
            disruptor = self._disruptor_by_cycle_kind[cycle.kind]

            outage = disruptor.disrupt(cycle)
            self._sleep_until(outage.ended_at)
            disruptor.restore(cycle.target_node)
            self._sleep(cycle.recover_seconds)

            completed.append(
                CycleRecord(
                    repetition=repetition,
                    kind=cycle.kind,
                    target_node=cycle.target_node,
                    impaired_at=outage.began_at,
                    recovered_at=outage.ended_at,
                    recovery_observed=outage.end_was_observed,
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

    def _sleep_until(self, moment: datetime) -> None:
        remaining = (moment - self._now()).total_seconds()
        self._sleep(max(0.0, remaining))

    def _restore_every_touched_node(self, cycles: Sequence[CycleRecord]) -> None:
        for kind, node_name in {(cycle.kind, cycle.target_node) for cycle in cycles}:
            try:
                self._disruptor_by_cycle_kind[kind].restore(node_name)
            except Exception as error:
                logger.error("could not restore %s after a %s cycle: %s", node_name, kind, error)


def _protocol_of(traffic: Traffic) -> str | None:
    if isinstance(traffic, NoTraffic):
        return None
    return traffic.protocol


def utc_now() -> datetime:
    return datetime.now(UTC)
