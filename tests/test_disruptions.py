from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from orchestrator.disruptions import (
    POD_FIELD_SEPARATOR,
    ChurnNeverRecovered,
    NoReadyPodToChurn,
    PodChurnDisruptor,
    WrongCycleKind,
)
from orchestrator.plan import CYCLE_PARSERS, Impairment, PartitionCycle, PodChurnCycle

TARGET = "staging-edge-2"
OLD_POD = ("uid-old", "mgen-receiver-old", "10.42.1.9", "True")
NEW_POD = ("uid-new", "mgen-receiver-new", "10.42.1.10", "True")


class TickingClock:
    def __init__(self) -> None:
        self._now = datetime(2026, 9, 7, 12, 0, tzinfo=UTC)

    def sleep(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)

    def __call__(self) -> datetime:
        return self._now


class KubectlSeeing:
    def __init__(self, listings: list[list[tuple[str, str, str, str]]]) -> None:
        self._listings = listings
        self.commands: list[str] = []

    def read(self, arguments: str) -> str:
        self.commands.append(arguments)
        if "get pods" not in arguments:
            return ""
        pods = self._listings.pop(0) if len(self._listings) > 1 else self._listings[0]
        return "".join(POD_FIELD_SEPARATOR.join(pod) + "\n" for pod in pods)

    @property
    def deletions(self) -> list[str]:
        return [command for command in self.commands if "delete pod" in command]


def a_churn(kubectl: KubectlSeeing, clock: TickingClock) -> PodChurnDisruptor:
    return PodChurnDisruptor(
        kubectl=kubectl,
        namespace="testbed-system",
        pod_selector="app.kubernetes.io/name=mgen-receiver",
        now=clock,
        sleep=clock.sleep,
        seconds_between_pod_checks=2,
    )


def a_churn_cycle(ready_timeout_seconds: int = 30) -> PodChurnCycle:
    return PodChurnCycle(target_node=TARGET, recover_seconds=5, ready_timeout_seconds=ready_timeout_seconds)


def test_a_churn_recovery_is_stamped_when_the_new_pod_is_ready_not_when_it_was_deleted() -> None:
    clock = TickingClock()
    terminating = ("uid-old", "mgen-receiver-old", "10.42.1.9", "False")
    pending = ("uid-new", "mgen-receiver-new", "", "")
    kubectl = KubectlSeeing([[OLD_POD], [terminating], [terminating, pending], [pending], [NEW_POD]])

    outage = a_churn(kubectl, clock).disrupt(a_churn_cycle())

    assert kubectl.deletions == ["-n testbed-system delete pod mgen-receiver-old --wait=false"]
    assert outage.end_was_observed is True
    assert (outage.ended_at - outage.began_at).total_seconds() == pytest.approx(8.0), (
        "four checks two seconds apart passed before the replacement was ready; stamping the "
        "deletion instead would report a recovery time of zero for every churn"
    )


def test_churn_refuses_when_no_ready_receiver_pod_exists_on_the_target_node() -> None:
    clock = TickingClock()
    kubectl = KubectlSeeing([[("uid-old", "mgen-receiver-old", "10.42.1.9", "False")]])

    with pytest.raises(NoReadyPodToChurn, match="0 ready pods"):
        a_churn(kubectl, clock).disrupt(a_churn_cycle())

    assert kubectl.deletions == []


def test_churn_refuses_when_two_ready_receiver_pods_share_the_target_node() -> None:
    clock = TickingClock()
    kubectl = KubectlSeeing([[OLD_POD, NEW_POD]])

    with pytest.raises(NoReadyPodToChurn, match="2 ready pods"):
        a_churn(kubectl, clock).disrupt(a_churn_cycle())

    assert kubectl.deletions == [], (
        "with two ready pods the receiver would keep answering from the other one and the "
        "outage would measure nothing"
    )


def test_a_pod_that_never_comes_back_fails_the_cycle_at_the_timeout() -> None:
    clock = TickingClock()
    kubectl = KubectlSeeing([[OLD_POD], [("uid-new", "mgen-receiver-new", "", "False")]])

    with pytest.raises(ChurnNeverRecovered, match="within 30s"):
        a_churn(kubectl, clock).disrupt(a_churn_cycle(ready_timeout_seconds=30))


def test_the_old_pod_becoming_ready_again_is_not_mistaken_for_recovery() -> None:
    clock = TickingClock()
    kubectl = KubectlSeeing([[OLD_POD], [OLD_POD]])

    with pytest.raises(ChurnNeverRecovered):
        a_churn(kubectl, clock).disrupt(a_churn_cycle(ready_timeout_seconds=10))


def test_restoring_after_churn_never_deletes_anything() -> None:
    clock = TickingClock()
    kubectl = KubectlSeeing([[NEW_POD]])

    a_churn(kubectl, clock).restore(TARGET)

    assert kubectl.deletions == []


def test_a_pod_without_an_address_yet_is_read_as_not_ready() -> None:
    clock = TickingClock()
    kubectl = KubectlSeeing([[("uid-new", "mgen-receiver-new", "", "")]])

    with pytest.raises(NoReadyPodToChurn):
        a_churn(kubectl, clock).restore(TARGET)


def test_the_churn_disruptor_refuses_a_partition_cycle() -> None:
    clock = TickingClock()
    partition = PartitionCycle(
        target_node=TARGET,
        impairment=Impairment(delay_ms=0, jitter_ms=0, loss_percent=100.0),
        hold_seconds=5,
        recover_seconds=5,
    )

    with pytest.raises(WrongCycleKind):
        a_churn(KubectlSeeing([[OLD_POD]]), clock).disrupt(partition)


def test_every_cycle_kind_a_plan_can_name_has_a_disruptor() -> None:
    from orchestrator.wiring import Environment

    environment = Environment(
        name="unit",
        ssh_user_by_node={"unit-cloud-1": "debian"},
        address_by_node={"unit-cloud-1": "10.0.0.1"},
        data_interface_by_node={},
        node_by_traffic_role={},
        cloud_node="unit-cloud-1",
    )

    wired = environment.disruptors(now=TickingClock(), sleep=lambda seconds: None)

    assert set(wired) == set(CYCLE_PARSERS), (
        "a cycle kind the plan loader accepts but no environment can drive would be refused "
        "only at run time, after somebody has already scheduled the testbed for it"
    )
