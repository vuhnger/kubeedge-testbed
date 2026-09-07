from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from orchestrator import ExperimentRunner, MgenTraffic, PlanError, load_plan
from orchestrator.disruptions import NetemDisruptor
from orchestrator.drivers import RemoteShell
from orchestrator.plan import Impairment
from orchestrator.ports import ClusterState
from orchestrator.runner import MeasuredTestbed
from testbed.arms import shape_of

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
EXPERIMENT_FILES = sorted((REPOSITORY_ROOT / "experiments").glob("*.yaml"))

MINIMAL_PLAN = {
    "name": "unit",
    "environment": "staging",
    "repetitions": 2,
    "traffic": {"script": "constant-udp.mgn", "protocol": "UDP", "duration_seconds": 60},
    "cycles": [
        {
            "target_node": "staging-edge-2",
            "hold_seconds": 5,
            "recover_seconds": 5,
            "impairment": {"loss_percent": 100},
        }
    ],
}


class RecordingImpairmentDriver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def apply(
        self,
        node_name: str,
        interface: str,
        impairment: Impairment,
        restore_after_seconds: int,
    ) -> None:
        self.calls.append(("apply", node_name, interface))

    def clear(self, node_name: str, interface: str) -> None:
        self.calls.append(("clear", node_name, interface))


class RecordingTrafficDriver:
    def __init__(
        self,
        fail_on_start: bool = False,
        packets_the_receiver_sees: int = 1,
        sender_keeps_transmitting: bool = True,
    ) -> None:
        self.calls: list[str] = []
        self._fail_on_start = fail_on_start
        self._packets_the_receiver_sees = packets_the_receiver_sees
        self._sender_keeps_transmitting = sender_keeps_transmitting
        self._packets_emitted = 0
        self._started = False

    def start(self, script_name: str, duration_seconds: int) -> None:
        self.calls.append("start")
        if self._fail_on_start:
            raise RuntimeError("mgen sender pod is not running")
        self._started = True

    def stop(self) -> None:
        self.calls.append("stop")

    def packets_sent(self) -> int:
        if not self._started:
            return 0
        if self._sender_keeps_transmitting or self._packets_emitted == 0:
            self._packets_emitted += self._packets_the_receiver_sees
        return self._packets_emitted

    def packets_received(self) -> int:
        return self._packets_the_receiver_sees if self._started else 0

    def collect_logs(self, destination_directory: str) -> list[str]:
        self.calls.append("collect_logs")
        return [f"{destination_directory}/sender.log"]


class RecordingNodeMetricsCollector:
    def __init__(self, nothing_to_collect: bool = False) -> None:
        self.calls: list[str] = []
        self._nothing_to_collect = nothing_to_collect

    def collect(self, destination_directory: str) -> list[str]:
        self.calls.append("collect")
        if self._nothing_to_collect:
            raise RuntimeError("the collector wrote nothing on this node")
        return [f"{destination_directory}/edge.metrics.ndjson"]


class ClusterShapedFor:
    def __init__(self, arm: str = "edgemesh", agents: int = 3) -> None:
        shape = shape_of(arm)
        self.calls = 0
        self._state = ClusterState(
            edgemesh_agents_desired=agents if shape.edgemesh_deployed else 0,
            edgemesh_agents_ready=agents if shape.edgemesh_deployed else 0,
            nodes_still_running_edgemesh=(),
            traffic_pods_on_host_network=shape.traffic_on_host_network,
            deployed_revision="main@sha1:abc123",
            edge_image="ghcr.io/vuhnger/mgen:0.10.0",
        )

    def observe(self) -> ClusterState:
        self.calls += 1
        return self._state


class FrozenClock:
    def __init__(self) -> None:
        self._now = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)

    def __call__(self) -> datetime:
        return self._now


def write_plan(directory: Path, document: dict) -> Path:
    path = directory / "unit.yaml"
    path.write_text(yaml.safe_dump(document))
    return path


def build_runner(
    impairment_driver,
    traffic_driver,
    clock: FrozenClock,
    node_metrics_collector=None,
    cluster_state=None,
) -> ExperimentRunner:
    testbed = MeasuredTestbed(
        disruptor_by_cycle_kind={
            "partition": NetemDisruptor(
                netem=impairment_driver,
                data_interface_of=lambda node_name: "eth0",
                now=clock,
            )
        },
        traffic_driver=traffic_driver,
        node_metrics_collector=node_metrics_collector or RecordingNodeMetricsCollector(),
        cluster_state=cluster_state or ClusterShapedFor("edgemesh"),
    )
    return ExperimentRunner(testbed, sleep=clock.advance, now=clock)


def test_the_arm_is_checked_before_any_traffic_is_started(tmp_path: Path) -> None:
    from orchestrator.cluster import ArmMismatch

    traffic_driver = RecordingTrafficDriver()
    plan = load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "arm": "direct"}))

    with pytest.raises(ArmMismatch, match="'direct' arm"):
        build_runner(
            RecordingImpairmentDriver(),
            traffic_driver,
            FrozenClock(),
            cluster_state=ClusterShapedFor("edgemesh"),
        ).run(plan, str(tmp_path))

    assert traffic_driver.calls == [], (
        "traffic started under the wrong arm would be a measurement filed under a label it does not deserve"
    )


def test_the_run_manifest_records_the_arm_and_the_deployed_revision(tmp_path: Path) -> None:
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))
    record = build_runner(RecordingImpairmentDriver(), RecordingTrafficDriver(), FrozenClock()).run(
        plan, str(tmp_path / "logs")
    )

    assert record.arm == "edgemesh"
    assert record.git_revision == "main@sha1:abc123", (
        "without the deployed revision nobody can say which manifests produced a number"
    )
    assert record.edge_image_tag == "ghcr.io/vuhnger/mgen:0.10.0"


IDLE_PLAN = {
    "name": "idle",
    "environment": "staging",
    "repetitions": 1,
    "baseline_seconds": 30,
    "traffic": {"kind": "none"},
    "cycles": [],
}


def test_an_idle_run_starts_no_traffic_and_still_collects_cost(tmp_path: Path) -> None:
    traffic_driver = RecordingTrafficDriver()
    collector = RecordingNodeMetricsCollector()
    clock = FrozenClock()
    plan = load_plan(write_plan(tmp_path, IDLE_PLAN))

    record = build_runner(RecordingImpairmentDriver(), traffic_driver, clock, collector).run(
        plan, str(tmp_path / "logs")
    )

    assert traffic_driver.calls == [], (
        "an idle run is the cost of the platform with nothing to carry; any packet sent would "
        "put load into the number it exists to isolate"
    )
    assert collector.calls == ["collect"]
    assert record.traffic_kind == "none"
    assert record.protocol is None
    assert record.collected_logs == []
    assert (record.finished_at - record.started_at).total_seconds() == 30.0


def test_the_runner_asks_the_disruptor_for_the_cycle_kind(tmp_path: Path) -> None:
    from orchestrator.ports import Outage

    class RecordingDisruptor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        def disrupt(self, cycle) -> Outage:
            self.calls.append(("disrupt", cycle.target_node))
            return Outage(began_at=clock(), ended_at=clock() + timedelta(seconds=7), end_was_observed=True)

        def restore(self, target_node: str) -> None:
            self.calls.append(("restore", target_node))

    clock = FrozenClock()
    churn = RecordingDisruptor()
    partition = RecordingDisruptor()
    testbed = MeasuredTestbed(
        disruptor_by_cycle_kind={"partition": partition, "pod-churn": churn},
        traffic_driver=RecordingTrafficDriver(),
        node_metrics_collector=RecordingNodeMetricsCollector(),
        cluster_state=ClusterShapedFor("edgemesh"),
    )
    churn_cycle = {
        "kind": "pod-churn",
        "target_node": "staging-edge-2",
        "recover_seconds": 5,
        "ready_timeout_seconds": 30,
    }
    plan = load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "repetitions": 1, "cycles": [churn_cycle]}))

    record = ExperimentRunner(testbed, sleep=clock.advance, now=clock).run(plan, str(tmp_path / "logs"))

    assert churn.calls == [
        ("disrupt", "staging-edge-2"),
        ("restore", "staging-edge-2"),
        ("restore", "staging-edge-2"),
    ]
    assert partition.calls == [], (
        "a churn cycle handed to the netem disruptor would cut a link nobody planned to cut"
    )
    assert record.cycles[0].kind == "pod-churn"
    assert record.cycles[0].recovery_observed is True
    assert (record.cycles[0].recovered_at - record.cycles[0].impaired_at).total_seconds() == 7, (
        "an observed recovery must be stamped when the disruptor saw it, not at a planned hold"
    )


def test_a_cycle_kind_without_a_disruptor_is_refused_before_traffic_starts(tmp_path: Path) -> None:
    from orchestrator.runner import NoDisruptorForCycleKind

    traffic_driver = RecordingTrafficDriver()
    churn_cycle = {
        "kind": "pod-churn",
        "target_node": "staging-edge-2",
        "recover_seconds": 5,
        "ready_timeout_seconds": 30,
    }
    plan = load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "cycles": [churn_cycle]}))

    with pytest.raises(NoDisruptorForCycleKind, match="pod-churn"):
        build_runner(RecordingImpairmentDriver(), traffic_driver, FrozenClock()).run(plan, str(tmp_path))

    assert traffic_driver.calls == [], (
        "starting traffic before finding out the cycle cannot run leaves a half-run to throw away"
    )


def test_a_scheduled_recovery_is_recorded_as_not_observed(tmp_path: Path) -> None:
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))
    record = build_runner(RecordingImpairmentDriver(), RecordingTrafficDriver(), FrozenClock()).run(
        plan, str(tmp_path / "logs")
    )

    assert all(cycle.kind == "partition" for cycle in record.cycles)
    assert not any(cycle.recovery_observed for cycle in record.cycles), (
        "netem restores itself on the node at a planned deadline; calling that observed would "
        "lend the recovery timestamp a precision nobody measured"
    )
    assert record.arm == "edgemesh"
    assert record.traffic_kind == "mgen"
    assert record.protocol == "UDP"


@pytest.mark.parametrize("path", EXPERIMENT_FILES, ids=lambda path: path.stem)
def test_every_committed_experiment_plan_loads(path: Path) -> None:
    plan = load_plan(path)
    assert plan.cycles or plan.is_idle, (
        "a committed plan with traffic and no cycles would run traffic and measure no disruption"
    )


MGEN_SCRIPT_DIRECTORY = REPOSITORY_ROOT / "workloads" / "base" / "mgen" / "scripts"
MGEN_KUSTOMIZATION = REPOSITORY_ROOT / "workloads" / "base" / "mgen" / "kustomization.yaml"


def protocol_declared_by(script: Path) -> str:
    for line in script.read_text().splitlines():
        words = line.split()
        if len(words) > 3 and words[1] == "ON":
            return words[3]
    raise AssertionError(f"{script.name} never turns a flow on")


def scripts_shipped_in_the_config_map() -> set[str]:
    document = yaml.safe_load(MGEN_KUSTOMIZATION.read_text())
    generator = next(entry for entry in document["configMapGenerator"] if entry["name"] == "mgen-scripts")
    return {Path(file).name for file in generator["files"]}


@pytest.mark.parametrize("path", EXPERIMENT_FILES, ids=lambda path: path.stem)
def test_a_committed_plan_uses_a_script_of_its_own_protocol(path: Path) -> None:
    from orchestrator.plan import MgenTraffic

    plan = load_plan(path)
    if not isinstance(plan.traffic, MgenTraffic):
        pytest.skip("only mgen traffic runs a script")

    assert plan.traffic.script in scripts_shipped_in_the_config_map(), (
        f"{plan.traffic.script} is not in the mgen-scripts ConfigMap, so the sender would "
        "wait for a script that never arrives"
    )
    assert protocol_declared_by(MGEN_SCRIPT_DIRECTORY / plan.traffic.script) == plan.traffic.protocol, (
        "the plan's protocol labels the run and filters the sender count; a script of another "
        "protocol would make the run refuse its own traffic or file it under the wrong label"
    )


def test_the_sender_count_only_counts_packets_of_the_plans_protocol(monkeypatch) -> None:
    from orchestrator import drivers

    issued: list[str] = []
    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: issued.append(argv[-1]) or "0")
    driver = drivers.SpooledMgenDriver(
        shell=RemoteShell(
            ssh_user_by_node={"sender": "root", "receiver": "root"},
            address_by_node={"sender": "10.0.0.2", "receiver": "10.0.0.3"},
        ),
        sender_node="sender",
        receiver_node="receiver",
        protocol="TCP",
    )

    driver.packets_sent()

    assert any("SEND proto>TCP" in command for command in issued), (
        "a UDP flow left over from another script would otherwise count as this run's TCP traffic"
    )


def test_a_traffic_kind_without_a_driver_is_refused_by_the_wiring() -> None:
    from orchestrator.plan import ProbeTraffic
    from orchestrator.wiring import Environment, WiringError

    environment = Environment(
        name="unit",
        ssh_user_by_node={"unit-cloud-1": "debian"},
        address_by_node={"unit-cloud-1": "10.0.0.1"},
        data_interface_by_node={},
        node_by_traffic_role={"sender": "unit-edge-1", "receiver": "unit-edge-2"},
        cloud_node="unit-cloud-1",
    )

    with pytest.raises(WiringError, match="no driver for 'probe' traffic"):
        environment.traffic_driver(ProbeTraffic(protocol="TCP", duration_seconds=60), "run")


def test_runner_impairs_and_restores_once_per_repetition(tmp_path: Path) -> None:
    impairment_driver = RecordingImpairmentDriver()
    traffic_driver = RecordingTrafficDriver()
    clock = FrozenClock()

    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))
    record = build_runner(impairment_driver, traffic_driver, clock).run(plan, str(tmp_path / "logs"))

    applied = [call for call in impairment_driver.calls if call[0] == "apply"]
    assert len(applied) == plan.repetitions
    assert len(record.cycles) == plan.repetitions
    assert traffic_driver.calls == ["start", "stop", "collect_logs"]


def test_runner_restores_the_node_when_a_cycle_raises(tmp_path: Path) -> None:
    class FailingImpairmentDriver(RecordingImpairmentDriver):
        def apply(
            self,
            node_name: str,
            interface: str,
            impairment: Impairment,
            restore_after_seconds: int,
        ) -> None:
            super().apply(node_name, interface, impairment, restore_after_seconds)
            raise RuntimeError("ssh unreachable")

    impairment_driver = FailingImpairmentDriver()
    traffic_driver = RecordingTrafficDriver()
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))

    with pytest.raises(RuntimeError, match="ssh unreachable"):
        build_runner(impairment_driver, traffic_driver, FrozenClock()).run(plan, str(tmp_path))

    assert "stop" in traffic_driver.calls


def test_a_plan_without_cycles_is_rejected(tmp_path: Path) -> None:
    document = {**MINIMAL_PLAN, "cycles": []}
    with pytest.raises(PlanError, match="at least one entry under 'cycles'"):
        load_plan(write_plan(tmp_path, document))


def test_an_unsupported_protocol_is_rejected(tmp_path: Path) -> None:
    document = {**MINIMAL_PLAN, "traffic": {**MINIMAL_PLAN["traffic"], "protocol": "SCTP"}}
    with pytest.raises(PlanError, match="protocol 'SCTP'"):
        load_plan(write_plan(tmp_path, document))


def test_loss_above_one_hundred_percent_is_rejected(tmp_path: Path) -> None:
    cycle = {**MINIMAL_PLAN["cycles"][0], "impairment": {"loss_percent": 120}}
    with pytest.raises(PlanError, match="between 0 and 100"):
        load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "cycles": [cycle]}))


def test_total_seconds_covers_every_repetition(tmp_path: Path) -> None:
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))
    assert plan.total_seconds == 2 * (5 + 5)


def test_a_full_partition_that_leaves_the_node_reachable_is_a_failure(monkeypatch) -> None:
    from orchestrator import drivers

    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: "impaired\n")
    driver = drivers.SshNetemDriver(
        shell=RemoteShell(ssh_user_by_node={"edge": "root"}, address_by_node={"edge": "10.0.0.2"}),
        settle_seconds=0,
    )

    with pytest.raises(drivers.CommandFailed, match="still answers management traffic"):
        driver.apply("edge", "eth0", Impairment(delay_ms=0, jitter_ms=0, loss_percent=100.0), 30)


def test_the_deadline_reaches_the_node_before_the_link_degrades(monkeypatch) -> None:
    from orchestrator import drivers

    issued: list[str] = []
    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: issued.append(argv[-1]) or "")
    driver = drivers.SshNetemDriver(
        shell=RemoteShell(ssh_user_by_node={"edge": "root"}, address_by_node={"edge": "10.0.0.2"}),
        settle_seconds=0,
    )

    driver.apply("edge", "eth0", Impairment(delay_ms=0, jitter_ms=0, loss_percent=50.0), 30)

    scheduled = next(command for command in issued if "netem-hold" in command)
    assert scheduled == "/usr/local/bin/netem-hold eth0 30 loss 50.0%", (
        "the node owns both the deadline and the qdisc, so the orchestrator only names the "
        "interface, the hold and the impairment"
    )


def test_failing_to_impair_a_reachable_node_is_reported(monkeypatch) -> None:
    from orchestrator import drivers

    def fails_once_impairing(argv: list[str], timeout_seconds: int) -> str:
        if "netem-hold" in argv[-1]:
            raise drivers.CommandFailed("no route to host")
        return "fq_codel"

    monkeypatch.setattr(drivers, "run_command", fails_once_impairing)
    driver = drivers.SshNetemDriver(
        shell=RemoteShell(ssh_user_by_node={"edge": "root"}, address_by_node={"edge": "10.0.0.2"}),
        settle_seconds=0,
    )

    with pytest.raises(drivers.CommandFailed, match="no route to host"):
        driver.apply("edge", "eth0", Impairment(delay_ms=50, jitter_ms=5, loss_percent=1.0), 30)


def test_a_node_that_rejects_the_impairment_is_not_mistaken_for_a_partition(monkeypatch) -> None:
    from orchestrator import drivers

    def answers_with_a_missing_program(argv: list[str], timeout_seconds: int) -> str:
        if "netem-hold" in argv[-1]:
            raise drivers.CommandFailed("netem-hold: not found", exit_code=127)
        return "fq_codel"

    monkeypatch.setattr(drivers, "run_command", answers_with_a_missing_program)
    driver = drivers.SshNetemDriver(
        shell=RemoteShell(ssh_user_by_node={"edge": "root"}, address_by_node={"edge": "10.0.0.2"}),
        settle_seconds=0,
    )

    with pytest.raises(drivers.CommandFailed, match="not found"):
        driver.apply("edge", "eth0", Impairment(delay_ms=0, jitter_ms=0, loss_percent=100.0), 30)


def test_a_partial_impairment_that_cannot_be_applied_is_reported(monkeypatch) -> None:
    from orchestrator import drivers

    def always_fails(argv: list[str], timeout_seconds: int) -> str:
        raise drivers.CommandFailed("no route to host")

    monkeypatch.setattr(drivers, "run_command", always_fails)
    driver = drivers.SshNetemDriver(
        shell=RemoteShell(ssh_user_by_node={"edge": "root"}, address_by_node={"edge": "10.0.0.2"}),
    )

    with pytest.raises(drivers.CommandFailed, match="no route to host"):
        driver.apply("edge", "eth0", Impairment(delay_ms=50, jitter_ms=5, loss_percent=1.0), 30)


def test_the_impairment_schedules_its_own_restore_on_the_node(monkeypatch) -> None:
    from orchestrator import drivers

    issued: list[str] = []
    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: issued.append(argv[-1]) or "")
    driver = drivers.SshNetemDriver(
        shell=RemoteShell(
            ssh_user_by_node={"edge": "root"},
            address_by_node={"edge": "10.0.0.2"},
            jump_host="debian@10.0.0.1",
        ),
        settle_seconds=0,
    )

    driver.apply("edge", "eth0", Impairment(delay_ms=100, jitter_ms=10, loss_percent=0.0), 45)

    scheduled = next(command for command in issued if "netem-hold" in command)
    assert scheduled == "/usr/local/bin/netem-hold eth0 45 delay 100ms 10ms"
    assert "date" not in scheduled, (
        "a deadline read off the wall clock expires early when sysntpd steps a clock that "
        "started without a battery-backed time source"
    )


def write_inventory(directory: Path) -> Path:
    inventory = directory / "infra/ansible/inventory"
    inventory.mkdir(parents=True)

    (inventory / "unit.static.yaml").write_text(
        yaml.safe_dump(
            {
                "all": {
                    "children": {
                        "cloud": {
                            "hosts": {
                                "unit-cloud-1": {
                                    "ansible_user": "debian",
                                    "testbed_role": "cloud",
                                    "testbed_labels": {},
                                }
                            }
                        },
                        "edge": {
                            "hosts": {
                                "unit-edge-1": {
                                    "ansible_user": "root",
                                    "testbed_role": "edge",
                                    "testbed_data_interface": "eth0",
                                    "testbed_labels": {"testbed.thesis.uio.no/traffic-role": "sender"},
                                },
                                "unit-edge-2": {
                                    "ansible_user": "root",
                                    "testbed_role": "edge",
                                    "testbed_data_interface": "eth0",
                                    "testbed_labels": {"testbed.thesis.uio.no/traffic-role": "receiver"},
                                },
                            }
                        },
                    }
                }
            }
        )
    )
    (inventory / "unit.addresses.yaml").write_text(
        yaml.safe_dump(
            {
                "all": {
                    "hosts": {
                        "unit-cloud-1": {"ansible_host": "10.0.0.1"},
                        "unit-edge-1": {"ansible_host": "10.0.0.2"},
                        "unit-edge-2": {"ansible_host": "10.0.0.3"},
                    }
                }
            }
        )
    )
    return directory


def test_the_environment_is_wired_from_the_generated_inventory(tmp_path: Path) -> None:
    from orchestrator.wiring import load_environment

    environment = load_environment(write_inventory(tmp_path), "unit")

    assert environment.cloud_node == "unit-cloud-1"
    assert environment.data_interface_of("unit-edge-1") == "eth0"
    assert environment.node_with_traffic_role("sender") == "unit-edge-1"
    assert environment.node_with_traffic_role("receiver") == "unit-edge-2"
    assert environment.jump_host == "debian@10.0.0.1"


def test_the_traffic_driver_reaches_the_edge_nodes_through_the_cloud_node(tmp_path: Path) -> None:
    from orchestrator.wiring import load_environment

    environment = load_environment(write_inventory(tmp_path), "unit")
    traffic = environment.traffic_driver(
        MgenTraffic(script="constant-udp.mgn", protocol="UDP", duration_seconds=60), "unit-run"
    )
    netem = environment.netem_driver()

    assert traffic.shell.jump_host == environment.jump_host
    assert netem.shell.jump_host == environment.jump_host
    assert traffic.sender_node == "unit-edge-1"
    assert traffic.receiver_node == "unit-edge-2"
    assert environment.node_metrics_collector().nodes == ("unit-edge-1", "unit-edge-2")


def test_an_environment_without_an_address_file_says_what_to_run(tmp_path: Path) -> None:
    from orchestrator.wiring import WiringError, load_environment

    with pytest.raises(WiringError, match="testbed generate"):
        load_environment(tmp_path, "unit")


def test_a_missing_traffic_role_names_the_environment() -> None:
    from orchestrator.wiring import Environment, WiringError

    environment = Environment(
        name="unit",
        ssh_user_by_node={"unit-cloud-1": "debian"},
        address_by_node={"unit-cloud-1": "10.0.0.1"},
        data_interface_by_node={},
        node_by_traffic_role={"sender": "unit-edge-1"},
        cloud_node="unit-cloud-1",
    )

    with pytest.raises(WiringError, match="unit topology declares no node"):
        environment.node_with_traffic_role("receiver")


def test_reachability_is_never_answered_by_a_multiplexed_connection(monkeypatch) -> None:
    from orchestrator import drivers

    issued: list[list[str]] = []
    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: issued.append(argv) or "")
    driver = drivers.SshNetemDriver(
        shell=RemoteShell(ssh_user_by_node={"edge": "root"}, address_by_node={"edge": "10.0.0.2"}),
    )

    driver.clear("edge", "eth0")

    assert "ControlMaster=no" in issued[0], (
        "an open multiplexed connection answers even while the node is partitioned, "
        "so the probe would report a node reachable that is not"
    )
    assert "ControlPath=none" in issued[0]


def test_the_reachability_probe_has_its_own_short_deadline(monkeypatch) -> None:
    from orchestrator import drivers

    timeouts: list[int] = []

    def record(argv: list[str], timeout_seconds: int) -> str:
        timeouts.append(timeout_seconds)
        return ""

    monkeypatch.setattr(drivers, "run_command", record)
    driver = drivers.SshNetemDriver(
        shell=RemoteShell(
            ssh_user_by_node={"edge": "root"},
            address_by_node={"edge": "10.0.0.2"},
            jump_host="debian@10.0.0.1",
        ),
        settle_seconds=0,
    )

    with pytest.raises(drivers.CommandFailed):
        driver.apply("edge", "eth0", Impairment(delay_ms=0, jitter_ms=0, loss_percent=100.0), 20)

    assert timeouts[-1] < 20, (
        "ConnectTimeout only bounds the first hop, so a probe through a jump host hangs for the "
        "whole partition and then succeeds, reporting a node reachable that was cut off"
    )


def test_a_cycle_refuses_to_start_on_a_node_that_is_still_impaired(monkeypatch) -> None:
    from orchestrator import drivers

    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: "netem\n")
    driver = drivers.SshNetemDriver(
        shell=RemoteShell(ssh_user_by_node={"edge": "root"}, address_by_node={"edge": "10.0.0.2"}),
        reachability_timeout_seconds=0,
        settle_seconds=0,
    )

    with pytest.raises(drivers.CommandFailed, match="still impaired from an earlier cycle"):
        driver.apply("edge", "eth0", Impairment(delay_ms=0, jitter_ms=0, loss_percent=100.0), 20)


def test_a_partition_too_short_to_confirm_is_refused(monkeypatch) -> None:
    from orchestrator import drivers

    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: "fq_codel")
    driver = drivers.SshNetemDriver(
        shell=RemoteShell(ssh_user_by_node={"edge": "root"}, address_by_node={"edge": "10.0.0.2"}),
    )

    with pytest.raises(drivers.CommandFailed, match="leaves no room to confirm itself"):
        driver.apply("edge", "eth0", Impairment(delay_ms=0, jitter_ms=0, loss_percent=100.0), 10)


def test_the_partition_is_confirmed_long_before_it_expires(monkeypatch) -> None:
    from orchestrator import drivers

    driver = drivers.SshNetemDriver(
        shell=RemoteShell(ssh_user_by_node={"edge": "root"}, address_by_node={"edge": "10.0.0.2"}),
    )
    hold_seconds = 20
    spent_confirming = (
        driver.partition_confirmation_seconds + driver.settle_seconds + driver.probe_timeout_seconds
    )

    assert spent_confirming < hold_seconds, (
        "the probe has to land inside the partition, because a node whose impairment has already "
        "expired answers exactly like a node that was never impaired"
    )


def test_confirming_the_partition_does_not_extend_the_hold(tmp_path: Path) -> None:
    clock = FrozenClock()

    applied_at: list[datetime] = []

    class SlowToConfirmDriver(RecordingImpairmentDriver):
        def apply(
            self,
            node_name: str,
            interface: str,
            impairment: Impairment,
            restore_after_seconds: int,
        ) -> None:
            super().apply(node_name, interface, impairment, restore_after_seconds)
            applied_at.append(clock())
            clock.advance(3)

    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))
    hold_seconds = plan.cycles[0].hold_seconds
    record = build_runner(SlowToConfirmDriver(), RecordingTrafficDriver(), clock).run(
        plan, str(tmp_path / "logs")
    )

    cycle = record.cycles[0]
    assert cycle.impaired_at == applied_at[0], (
        "the node starts counting down when the impairment lands, so a window that opens once "
        "the confirmation is done reports a partition that had already begun"
    )
    assert (cycle.recovered_at - cycle.impaired_at).total_seconds() == hold_seconds


def test_a_run_whose_traffic_never_arrives_is_refused(tmp_path: Path) -> None:
    from orchestrator.runner import TrafficNeverArrived

    impairment_driver = RecordingImpairmentDriver()
    traffic_driver = RecordingTrafficDriver(packets_the_receiver_sees=0)
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))

    with pytest.raises(TrafficNeverArrived, match="the service path is already broken"):
        build_runner(impairment_driver, traffic_driver, FrozenClock()).run(plan, str(tmp_path))

    assert not [call for call in impairment_driver.calls if call[0] == "apply"], (
        "impairing a path that already carries nothing measures the path, not the impairment"
    )


def test_a_run_collects_the_node_cost_alongside_the_traffic_logs(tmp_path: Path) -> None:
    impairment_driver = RecordingImpairmentDriver()
    traffic_driver = RecordingTrafficDriver()
    collector = RecordingNodeMetricsCollector()
    clock = FrozenClock()
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))

    record = build_runner(impairment_driver, traffic_driver, clock, collector).run(plan, "/tmp/run")

    assert collector.calls == ["collect"], (
        "cost is one of the questions the thesis asks, so a run that never collects the node "
        "samples answers it with silence rather than with a number"
    )
    assert record.collected_node_metrics == ["/tmp/run/edge.metrics.ndjson"]


def test_a_node_with_an_empty_spool_refuses_to_pass_as_zero_cost(monkeypatch) -> None:
    from orchestrator import drivers

    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: "")
    collector = drivers.SpooledNodeMetricsCollector(
        shell=RemoteShell(ssh_user_by_node={"edge": "root"}, address_by_node={"edge": "10.0.0.2"}),
        nodes=("edge",),
    )

    with pytest.raises(drivers.CommandFailed, match="would report no cost at all"):
        collector.collect("/tmp/run")


def test_node_samples_from_outside_the_run_are_left_out(tmp_path: Path) -> None:
    import json

    from orchestrator.store import store_run

    def sample(observed_at: str) -> str:
        return json.dumps(
            {
                "nodeName": "edge",
                "environment": "unit",
                "observedAt": observed_at,
                "cpuBusyJiffies": 1,
                "cpuTotalJiffies": 2,
                "memoryTotalBytes": 3,
                "memoryAvailableBytes": 4,
                "interfaces": [],
            }
        )

    (tmp_path / "run.json").write_text(
        json.dumps(
            {
                "run_id": "unit-run",
                "plan": "unit",
                "environment": "unit",
                "started_at": "2026-08-25T10:00:00+00:00",
                "finished_at": "2026-08-25T10:01:00+00:00",
                "cycles": [],
            }
        )
    )
    (tmp_path / "edge.metrics.ndjson").write_text(
        "\n".join(
            [
                sample("2026-08-25T09:00:00Z"),
                sample("2026-08-25T10:00:30Z"),
                sample("2026-08-25T11:00:00Z"),
            ]
        )
    )

    cursor = RecordingCursor()
    store_run(cursor, tmp_path)

    stored = [statement for statement in cursor.statements if "INSERT INTO node_sample" in statement]
    assert len(stored) == 1, (
        "the spool is append-only across the node's whole life, so ingesting all of it would "
        "average a 60s run over hours of idle time"
    )


class RecordingCursor:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement: str, parameters=()) -> None:
        self.statements.append(statement)

    def executemany(self, statement: str, parameters=()) -> None:
        for _ in parameters:
            self.statements.append(statement)


def test_a_baseline_is_measured_before_the_first_impairment(tmp_path: Path) -> None:
    impairment_driver = RecordingImpairmentDriver()
    traffic_driver = RecordingTrafficDriver()
    clock = FrozenClock()
    plan = load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "baseline_seconds": 45}))

    record = build_runner(impairment_driver, traffic_driver, clock).run(plan, str(tmp_path))

    first_impairment = min(cycle.impaired_at for cycle in record.cycles)
    assert (first_impairment - record.started_at).total_seconds() >= plan.baseline_seconds, (
        "the phase before the first partition is the only undisturbed comparison the run has, "
        "so it needs enough packets to be a baseline rather than a handful"
    )


def test_a_run_is_refused_when_the_sender_stops_partway_through(tmp_path: Path) -> None:
    from orchestrator.runner import SenderStopped

    impairment_driver = RecordingImpairmentDriver()
    traffic_driver = RecordingTrafficDriver(sender_keeps_transmitting=False)
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))

    with pytest.raises(SenderStopped):
        build_runner(impairment_driver, traffic_driver, FrozenClock()).run(plan, str(tmp_path))

    assert "stop" in traffic_driver.calls, (
        "a refused run still has to stop the sender and clear the impairment, or the next run "
        "measures this one's leftovers"
    )
    assert "collect_logs" not in traffic_driver.calls, (
        "a flow that died partway makes every later phase report a delivery ratio for traffic "
        "nobody sent, so the run must not be written as a result"
    )


def test_the_receiver_log_starts_empty_so_an_older_run_cannot_be_counted(monkeypatch) -> None:
    from orchestrator import drivers

    issued: list[str] = []
    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: issued.append(argv[-1]) or "")
    driver = drivers.SpooledMgenDriver(
        shell=RemoteShell(
            ssh_user_by_node={"sender": "root", "receiver": "root"},
            address_by_node={"sender": "10.0.0.2", "receiver": "10.0.0.3"},
        ),
        sender_node="sender",
        receiver_node="receiver",
        protocol="UDP",
    )

    driver.start("constant-udp.mgn", 60)

    assert any(command.startswith(": >") for command in issued), (
        "mgen appends to the receiver log, and sequence numbers restart every run, so an "
        "untruncated log lets a previous run's packet count as this run's delivery"
    )


def test_a_run_refuses_to_measure_a_sender_that_belongs_to_another_run(tmp_path: Path) -> None:
    class ReceiverHearsSomeoneElse(RecordingTrafficDriver):
        def packets_sent(self) -> int:
            return 0

    from orchestrator.runner import TrafficNeverArrived

    clock = FrozenClock()
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))

    with pytest.raises(TrafficNeverArrived, match="another run is still transmitting"):
        build_runner(RecordingImpairmentDriver(), ReceiverHearsSomeoneElse(), clock).run(plan, str(tmp_path))


def test_a_sender_that_will_not_fall_silent_stops_the_run_before_it_starts(monkeypatch) -> None:
    from orchestrator import drivers

    def always_transmitting(argv: list[str], timeout_seconds: int) -> str:
        return "4711\n" if drivers.MGEN_PROCESS_QUERY in argv[-1] else ""

    monkeypatch.setattr(drivers, "run_command", always_transmitting)
    monkeypatch.setattr(drivers.time, "sleep", lambda seconds: None)
    driver = drivers.SpooledMgenDriver(
        shell=RemoteShell(
            ssh_user_by_node={"sender": "root", "receiver": "root"},
            address_by_node={"sender": "10.0.0.2", "receiver": "10.0.0.3"},
        ),
        sender_node="sender",
        receiver_node="receiver",
        protocol="UDP",
        seconds_to_wait_for_the_sender_to_fall_silent=2,
    )

    with pytest.raises(drivers.CommandFailed, match="belongs to an earlier run"):
        driver.start("constant-udp.mgn", 60)


def test_stopping_the_sender_uses_a_program_that_exists_on_openwrt() -> None:
    from orchestrator import drivers

    assert "pkill" not in drivers.MGEN_KILL_COMMAND, (
        "busybox on the OpenWrt image ships killall and pgrep but no pkill, and the old "
        "'|| true' turned command-not-found into success so the sender was never stopped"
    )
    assert "pkill" not in drivers.MGEN_PROCESS_QUERY
