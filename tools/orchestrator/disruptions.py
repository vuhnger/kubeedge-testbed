from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from .cluster import TRAFFIC_RECEIVER_POD_SELECTOR, WORKLOAD_NAMESPACE
from .drivers import KubectlOnCloudNode, SshNetemDriver
from .plan import PartitionCycle, PodChurnCycle

logger = logging.getLogger(__name__)

POD_FIELD_SEPARATOR = "\t"


@dataclass(frozen=True)
class Outage:
    began_at: datetime
    ended_at: datetime
    end_was_observed: bool


POD_LISTING_JSONPATH = (
    "{range .items[*]}{.metadata.uid}{'\\t'}{.metadata.name}{'\\t'}{.status.podIP}{'\\t'}"
    "{.status.conditions[?(@.type=='Ready')].status}{'\\n'}{end}"
)


class NoReadyPodToChurn(RuntimeError):
    pass


class ChurnNeverRecovered(RuntimeError):
    pass


@dataclass(frozen=True)
class ObservedPod:
    uid: str
    name: str
    ready: bool


# Disruptor
@dataclass(frozen=True)
class PodChurnDisruptor:
    kubectl: KubectlOnCloudNode
    now: Callable[[], datetime]
    sleep: Callable[[float], None]
    seconds_between_pod_checks: int = 2

    def disrupt(self, cycle: PodChurnCycle) -> Outage:
        victim = self._the_only_ready_pod_on(cycle.target_node)
        logger.info("deleting %s on %s", victim.name, cycle.target_node)
        began_at = self.now()
        self.kubectl.read(f"-n {WORKLOAD_NAMESPACE} delete pod {victim.name} --wait=false")
        replacement = self._wait_for_a_pod_other_than(victim, cycle)
        recovered_at = self.now()
        logger.info("%s is ready on %s, replacing %s", replacement.name, cycle.target_node, victim.name)
        return Outage(began_at=began_at, ended_at=recovered_at, end_was_observed=True)

    def restore(self, target_node: str) -> None:
        self._the_only_ready_pod_on(target_node)

    def observe(self, _target_node: str, outage: Outage) -> Outage:
        return outage

    def _the_only_ready_pod_on(self, node_name: str) -> ObservedPod:
        ready = [pod for pod in self._pods_on(node_name) if pod.ready]
        if len(ready) != 1:
            raise NoReadyPodToChurn(
                f"{len(ready)} ready pods match '{TRAFFIC_RECEIVER_POD_SELECTOR}' on {node_name}, and churn "
                "needs exactly one so the outage it measures belongs to a single replacement"
            )
        return ready[0]

    def _wait_for_a_pod_other_than(self, victim: ObservedPod, cycle: PodChurnCycle) -> ObservedPod:
        give_up_at = self.now() + timedelta(seconds=cycle.ready_timeout_seconds)
        while self.now() < give_up_at:
            self.sleep(self.seconds_between_pod_checks)
            replacements = [
                pod for pod in self._pods_on(cycle.target_node) if pod.ready and pod.uid != victim.uid
            ]
            if replacements:
                return replacements[0]
        raise ChurnNeverRecovered(
            f"no pod other than {victim.name} became ready on {cycle.target_node} within "
            f"{cycle.ready_timeout_seconds}s; the receiver never came back, so this cycle has "
            "no recovery time to record"
        )

    def _pods_on(self, node_name: str) -> list[ObservedPod]:
        listing = self.kubectl.read(
            f"-n {WORKLOAD_NAMESPACE} get pods -l {TRAFFIC_RECEIVER_POD_SELECTOR} "
            f'--field-selector spec.nodeName={node_name} -o jsonpath="{POD_LISTING_JSONPATH}"'
        )
        return [_pod_from(line) for line in listing.strip("' \n").splitlines() if line.strip()]


def _pod_from(line: str) -> ObservedPod:
    uid, name, _, ready = (field.strip() for field in line.split(POD_FIELD_SEPARATOR))
    return ObservedPod(uid=uid, name=name, ready=ready == "True")


@dataclass(frozen=True)
class NetemDisruptor:
    netem: SshNetemDriver
    data_interface_of: Callable[[str], str]
    now: Callable[[], datetime]

    def disrupt(self, cycle: PartitionCycle) -> Outage:
        interface = self.data_interface_of(cycle.target_node)
        logger.info("impairing %s on %s", cycle.target_node, interface)
        began_at = self.now()
        self.netem.apply(cycle.target_node, interface, cycle.impairment, cycle.hold_seconds)
        return Outage(
            began_at=began_at,
            ended_at=began_at + timedelta(seconds=cycle.hold_seconds),
            end_was_observed=False,
        )

    def restore(self, target_node: str) -> None:
        interface = self.data_interface_of(target_node)
        logger.info("restoring %s on %s", target_node, interface)
        self.netem.clear(target_node, interface)

    def observe(self, target_node: str, _outage: Outage) -> Outage:
        impaired_at, restored_at = self.netem.observed_window(
            target_node, self.data_interface_of(target_node)
        )
        return Outage(began_at=impaired_at, ended_at=restored_at, end_was_observed=True)
