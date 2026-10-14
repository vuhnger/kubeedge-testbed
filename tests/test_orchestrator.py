from __future__ import annotations

import shlex
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest
import yaml
from conftest import (
    MINIMAL_PLAN,
    FrozenClock,
    RemoteCommandAnswer,
    a_netem_driver,
    a_remote_shell,
    a_spooled_mgen_driver,
    an_environment,
    write_plan,
)
from orchestrator import ExperimentRunner, MgenTraffic, drivers, load_plan
from orchestrator.cluster import ArmMismatch, ClusterState
from orchestrator.disruptions import NetemDisruptor, Outage
from orchestrator.plan import Impairment, ProbeTraffic
from orchestrator.runner import (
    NoDisruptorForCycleKind,
    SenderStopped,
    TrafficNeverArrived,
)
from orchestrator.wiring import WiringError, load_environment

CHURN_CYCLE = {
    "kind": "pod-churn",
    "target_node": "staging-edge-2",
    "recover_seconds": 5,
    "ready_timeout_seconds": 30,
}
FULL_PARTITION = Impairment(delay_ms=0, jitter_ms=0, loss_percent=100.0)


NETEM_LANDS_AFTER = timedelta(milliseconds=250)
WARDEN_LIFTS_AFTER_THE_HOLD = timedelta(milliseconds=500)


class RecordingImpairmentDriver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.clock: FrozenClock | None = None
        self.window: tuple[datetime, datetime] | None = None

    def apply(
        self,
        node_name: str,
        interface: str,
        impairment: Impairment,
        restore_after_seconds: int,
    ) -> None:
        self.calls.append(("apply", node_name, interface))
        if self.clock:
            impaired_at = self.clock() + NETEM_LANDS_AFTER
            hold = timedelta(seconds=restore_after_seconds)
            self.window = (impaired_at, impaired_at + hold + WARDEN_LIFTS_AFTER_THE_HOLD)

    def clear(self, node_name: str, interface: str) -> None:
        self.calls.append(("clear", node_name, interface))

    def observed_window(self, node_name: str, interface: str) -> tuple[datetime, datetime]:
        self.calls.append(("observed_window", node_name, interface))
        assert self.window, "the fake stamps a window only when the runner hands it a clock"
        return self.window


class RecordingTrafficDriver:
    def __init__(self, packets_the_receiver_sees: int = 1, sender_keeps_transmitting: bool = True) -> None:
        self.calls: list[str] = []
        self._packets_the_receiver_sees = packets_the_receiver_sees
        self._sender_keeps_transmitting = sender_keeps_transmitting
        self._packets_emitted = 0
        self._started = False

    def start(self, script_name: str, duration_seconds: int) -> None:
        self.calls.append("start")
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
    def __init__(self) -> None:
        self.calls: list[str] = []

    def mark(self) -> dict[str, int]:
        self.calls.append("mark")
        return {"edge": 0}

    def collect(self, destination_directory: str, marks) -> list[str]:
        self.calls.append("collect")
        return [f"{destination_directory}/edge.metrics.ndjson"]


class RecordingConvergenceCollector:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.marks_handed_to_collect: dict[str, int] | None = None

    def mark(self) -> dict[str, int]:
        self.calls.append("mark")
        return {"edge": 41}

    def collect(self, destination_directory: str, marks) -> list[str]:
        self.calls.append("collect")
        self.marks_handed_to_collect = dict(marks)
        return [f"{destination_directory}/edge.convergence.ndjson"]


class ClusterRunningEdgemesh:
    def observe(self) -> ClusterState:
        return ClusterState(
            edgemesh_agents_desired=3,
            edgemesh_agents_ready=3,
            nodes_still_running_edgemesh=(),
            traffic_pods_on_host_network=False,
            deployed_revision="main@sha1:abc123",
            edge_image="ghcr.io/vuhnger/mgen:0.10.0",
        )


def build_runner(
    impairment_driver,
    traffic_driver,
    clock: FrozenClock,
    node_metrics_collector=None,
    convergence_collector=None,
) -> ExperimentRunner:
    impairment_driver.clock = clock
    return ExperimentRunner(
        disruptor_by_cycle_kind={
            "partition": NetemDisruptor(
                netem=impairment_driver,
                data_interface_of=lambda node_name: "eth0",
                now=clock,
            )
        },
        traffic_driver=traffic_driver,
        node_metrics_collector=node_metrics_collector or RecordingNodeMetricsCollector(),
        convergence_collector=convergence_collector or RecordingConvergenceCollector(),
        cluster_state=ClusterRunningEdgemesh(),
        sleep=clock.advance,
        now=clock,
    )


def test_the_arm_is_checked_before_any_traffic_is_started(tmp_path: Path) -> None:
    traffic_driver = RecordingTrafficDriver()
    plan = load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "arm": "direct"}))

    with pytest.raises(ArmMismatch, match="'direct' arm"):
        build_runner(RecordingImpairmentDriver(), traffic_driver, FrozenClock()).run(plan, str(tmp_path))

    assert traffic_driver.calls == [], (
        "traffic started under the wrong arm would be a measurement filed under a label it does not deserve"
    )


def test_a_run_impairs_once_per_repetition_and_records_where_and_under_what_it_ran(tmp_path: Path) -> None:
    impairment_driver = RecordingImpairmentDriver()
    traffic_driver = RecordingTrafficDriver()
    collector = RecordingNodeMetricsCollector()
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))
    logs = str(tmp_path / "logs")

    record = build_runner(impairment_driver, traffic_driver, FrozenClock(), collector).run(plan, logs)

    applied = [call for call in impairment_driver.calls if call[0] == "apply"]
    assert len(applied) == plan.repetitions
    assert len(record.cycles) == plan.repetitions
    assert traffic_driver.calls == ["start", "stop", "collect_logs"]
    assert collector.calls == ["mark", "collect"], (
        "cost is one of the questions the thesis asks, so a run that never collects the node "
        "samples answers it with silence rather than with a number"
    )
    assert record.collected_node_metrics == [f"{logs}/edge.metrics.ndjson"]
    assert all(cycle.kind == "partition" for cycle in record.cycles)
    assert all(cycle.recovery_observed for cycle in record.cycles), (
        "the node stamps when netem took effect and when it was lifted, so the window is measured"
    )
    assert record.arm == "edgemesh"
    assert record.traffic_kind == "mgen"
    assert record.protocol == "UDP"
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
    assert collector.calls == ["mark", "collect"]
    assert record.traffic_kind == "none"
    assert record.protocol is None
    assert record.collected_logs == []
    assert (record.finished_at - record.started_at).total_seconds() == 30.0


def test_the_runner_asks_the_disruptor_for_the_cycle_kind(tmp_path: Path) -> None:
    class RecordingDisruptor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        def disrupt(self, cycle) -> Outage:
            self.calls.append(("disrupt", cycle.target_node))
            return Outage(began_at=clock(), ended_at=clock() + timedelta(seconds=7), end_was_observed=True)

        def restore(self, target_node: str) -> None:
            self.calls.append(("restore", target_node))

        def observe(self, target_node: str, outage: Outage) -> Outage:
            return outage

    clock = FrozenClock()
    churn = RecordingDisruptor()
    partition = RecordingDisruptor()
    runner = ExperimentRunner(
        disruptor_by_cycle_kind={"partition": partition, "pod-churn": churn},
        traffic_driver=RecordingTrafficDriver(),
        node_metrics_collector=RecordingNodeMetricsCollector(),
        convergence_collector=RecordingConvergenceCollector(),
        cluster_state=ClusterRunningEdgemesh(),
        sleep=clock.advance,
        now=clock,
    )
    plan = load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "repetitions": 1, "cycles": [CHURN_CYCLE]}))

    record = runner.run(plan, str(tmp_path / "logs"))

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
    traffic_driver = RecordingTrafficDriver()
    plan = load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "cycles": [CHURN_CYCLE]}))

    with pytest.raises(NoDisruptorForCycleKind, match="pod-churn"):
        build_runner(RecordingImpairmentDriver(), traffic_driver, FrozenClock()).run(plan, str(tmp_path))

    assert traffic_driver.calls == [], (
        "starting traffic before finding out the cycle cannot run leaves a half-run to throw away"
    )


def test_the_sender_count_only_counts_packets_of_the_plans_protocol(monkeypatch) -> None:

    issued: list[str] = []
    driver = a_spooled_mgen_driver(
        monkeypatch, lambda argv, timeout_seconds: issued.append(argv[-1]) or "0", protocol="TCP"
    )

    driver.packets_sent()

    assert any("SEND proto>TCP" in command for command in issued), (
        "a UDP flow left over from another script would otherwise count as this run's TCP traffic"
    )


class UnknownTraffic:
    kind = "smoke"


def test_a_traffic_kind_without_a_driver_is_refused_by_the_wiring() -> None:
    environment = an_environment(node_by_traffic_role={"sender": "unit-edge-1", "receiver": "unit-edge-2"})

    with pytest.raises(WiringError, match="no driver for 'smoke' traffic"):
        environment.traffic_driver(UnknownTraffic(), "run")


def test_probe_traffic_is_wired_to_the_probe_driver() -> None:
    environment = an_environment(node_by_traffic_role={"sender": "unit-edge-1", "receiver": "unit-edge-2"})

    driver = environment.traffic_driver(ProbeTraffic(protocol="TCP", duration_seconds=60), "run-7")

    assert isinstance(driver, drivers.ProbeDriver)
    assert driver.sender_node == "unit-edge-1"
    assert driver.run_id == "run-7"


PROBE_PLAN = {**MINIMAL_PLAN, "traffic": {"kind": "probe", "protocol": "UDP", "duration_seconds": 60}}


def test_a_probe_run_starts_no_mgen_sender_and_is_not_guarded_for_packets(tmp_path: Path) -> None:
    traffic_driver = RecordingTrafficDriver(packets_the_receiver_sees=0)
    plan = load_plan(write_plan(tmp_path, PROBE_PLAN))

    record = build_runner(RecordingImpairmentDriver(), traffic_driver, FrozenClock()).run(
        plan, str(tmp_path / "logs")
    )

    assert traffic_driver.calls == ["start", "stop", "collect_logs"]
    assert record.traffic_kind == "probe", (
        "the probe is request-driven and counts nothing, so guarding it as an mgen sender would "
        "abort a healthy run for never emitting a packet it was never meant to emit"
    )


def a_collector(role: str, require_samples: bool = False) -> drivers.SpooledCollector:
    return drivers.SpooledCollector(
        shell=a_remote_shell("edge"),
        nodes=("edge",),
        spool_path=f"/srv/testbed/{role}.ndjson",
        role=role,
        require_samples=require_samples,
    )


def test_the_probe_request_is_written_to_the_sender_nodes_spool(monkeypatch) -> None:
    issued: list[str] = []
    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: issued.append(argv[-1]) or "")
    driver = drivers.ProbeDriver(
        shell=a_remote_shell("sender"),
        sender_node="sender",
        run_id="probe-42",
    )

    driver.start("probe", 90)

    assert any(
        "cat > /srv/testbed/probe/request <<'REQUEST'\nprobe-42\nconstant\n90\n" in command
        for command in issued
    ), "the probe watches /srv/testbed/probe for a request naming the run, the profile and the seconds"


def test_the_probe_spool_is_collected_as_the_sender_probe_file(monkeypatch, tmp_path: Path) -> None:
    issued: list[str] = []

    def answer(argv: list[str], timeout_seconds: int) -> str:
        issued.append(argv[-1])
        return '{"ok": true}\n'

    monkeypatch.setattr(drivers, "run_command", answer)
    driver = drivers.ProbeDriver(
        shell=a_remote_shell("sender"),
        sender_node="sender",
        run_id="probe-42",
    )

    written = driver.collect_logs(str(tmp_path))

    assert written == [str(tmp_path / "sender.probe.ndjson")]
    assert (tmp_path / "sender.probe.ndjson").read_text() == '{"ok": true}\n'
    assert any("cat /srv/testbed/probe/probe-42.ndjson" in command for command in issued)


def test_the_convergence_spool_is_marked_before_the_run_and_tailed_after(tmp_path: Path) -> None:
    convergence = RecordingConvergenceCollector()
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))
    logs = str(tmp_path / "logs")

    record = build_runner(
        RecordingImpairmentDriver(),
        RecordingTrafficDriver(),
        FrozenClock(),
        convergence_collector=convergence,
    ).run(plan, logs)

    assert convergence.calls == ["mark", "collect"], (
        "convergence is an append-only spool, so the run owns only the bytes added between the "
        "pre-run mark and the tail that follows it"
    )
    assert convergence.marks_handed_to_collect == {"edge": 41}
    assert record.collected_convergence == [f"{logs}/edge.convergence.ndjson"]


def test_only_the_convergence_appended_during_the_run_is_copied(monkeypatch, tmp_path: Path) -> None:
    issued: list[str] = []

    def answer(argv: list[str], timeout_seconds: int) -> str:
        command = argv[-1]
        issued.append(command)
        return "100\n" if "ls -l" in command else "converged-during-the-run\n"

    monkeypatch.setattr(drivers, "run_command", answer)
    collector = a_collector("convergence")

    marks = collector.mark()
    written = collector.collect(str(tmp_path), marks)

    assert marks == {"edge": 100}
    assert any("tail -c +101 " in command for command in issued), (
        "tailing from the first byte after the pre-run size copies the run's own lines, not the "
        "history that was already on the node when it started"
    )
    assert (tmp_path / "edge.convergence.ndjson").read_text() == "converged-during-the-run\n"
    assert written == [str(tmp_path / "edge.convergence.ndjson")]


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


def fails_once_impairing(argv: list[str], timeout_seconds: int) -> str:
    if "netem-hold" in argv[-1]:
        raise drivers.CommandFailed("no route to host")
    return "fq_codel"


def answers_with_a_missing_program(argv: list[str], timeout_seconds: int) -> str:
    if "netem-hold" in argv[-1]:
        raise drivers.CommandFailed("netem-hold: not found", exit_code=127)
    return "fq_codel"


class RefusedImpairment(NamedTuple):
    answer: RemoteCommandAnswer
    settings: dict
    impairment: Impairment
    hold_seconds: int
    message: str


REFUSED_IMPAIRMENTS = [
    pytest.param(
        RefusedImpairment(
            lambda argv, timeout_seconds: "impaired\n",
            {"settle_seconds": 0},
            FULL_PARTITION,
            30,
            "still answers management traffic",
        ),
        id="a full partition that leaves the node reachable",
    ),
    pytest.param(
        RefusedImpairment(
            fails_once_impairing,
            {"settle_seconds": 0},
            Impairment(delay_ms=50, jitter_ms=5, loss_percent=1.0),
            30,
            "no route to host",
        ),
        id="failing to impair a reachable node",
    ),
    pytest.param(
        RefusedImpairment(
            answers_with_a_missing_program, {"settle_seconds": 0}, FULL_PARTITION, 30, "not found"
        ),
        id="a node that rejects the impairment is not mistaken for a partition",
    ),
    pytest.param(
        RefusedImpairment(
            lambda argv, timeout_seconds: "netem\n",
            {"reachability_timeout_seconds": 0, "settle_seconds": 0},
            FULL_PARTITION,
            20,
            "still impaired from an earlier cycle",
        ),
        id="a node still impaired from an earlier cycle",
    ),
    pytest.param(
        RefusedImpairment(
            lambda argv, timeout_seconds: "fq_codel",
            {},
            FULL_PARTITION,
            10,
            "leaves no room to confirm itself",
        ),
        id="a partition too short to confirm",
    ),
]


@pytest.mark.parametrize("case", REFUSED_IMPAIRMENTS)
def test_the_netem_driver_refuses_an_impairment_it_cannot_stand_behind(
    monkeypatch, case: RefusedImpairment
) -> None:
    driver = a_netem_driver(monkeypatch, case.answer, **case.settings)

    with pytest.raises(drivers.CommandFailed, match=case.message):
        driver.apply("edge", "eth0", case.impairment, case.hold_seconds)


@pytest.mark.parametrize(
    ("impairment", "hold_seconds", "expected_command"),
    [
        pytest.param(
            Impairment(delay_ms=0, jitter_ms=0, loss_percent=50.0),
            30,
            "/usr/local/bin/netem-hold eth0 30 loss 50.0%",
            id="loss",
        ),
        pytest.param(
            Impairment(delay_ms=100, jitter_ms=10, loss_percent=0.0),
            45,
            "/usr/local/bin/netem-hold eth0 45 delay 100ms 10ms",
            id="delay",
        ),
    ],
)
def test_the_node_is_handed_the_hold_and_the_impairment_and_schedules_its_own_restore(
    monkeypatch, impairment: Impairment, hold_seconds: int, expected_command: str
) -> None:
    issued: list[str] = []
    driver = a_netem_driver(
        monkeypatch,
        lambda argv, timeout_seconds: issued.append(argv[-1]) or "",
        jump_host="debian@10.0.0.1",
        settle_seconds=0,
    )

    driver.apply("edge", "eth0", impairment, hold_seconds)

    scheduled = next(command for command in issued if "netem-hold" in command)
    assert scheduled == expected_command, (
        "the node owns both the deadline and the qdisc, so the orchestrator only names the "
        "interface, the hold and the impairment"
    )
    assert "date" not in scheduled, (
        "a deadline read off the wall clock expires early when sysntpd steps a clock that "
        "started without a battery-backed time source"
    )


def test_the_window_is_read_from_the_stamps_the_node_wrote(monkeypatch) -> None:
    window = "impaired 1787572801.25\nrestored 1787572806.75\n"
    driver = a_netem_driver(monkeypatch, lambda argv, timeout_seconds: window)

    impaired_at, restored_at = driver.observed_window("edge", "eth0")

    assert impaired_at == datetime(2026, 8, 24, 12, 0, 1, 250000, tzinfo=UTC)
    assert (restored_at - impaired_at).total_seconds() == 5.5


def test_a_window_the_node_never_closed_fails_the_cycle(monkeypatch) -> None:
    driver = a_netem_driver(
        monkeypatch, lambda argv, timeout_seconds: "impaired 1787572801.25\n", window_timeout_seconds=0
    )

    with pytest.raises(drivers.CommandFailed, match="'restored'"):
        driver.observed_window("edge", "eth0")


def test_lifting_the_impairment_stamps_the_window_only_when_netem_was_still_there(monkeypatch) -> None:
    issued: list[str] = []
    driver = a_netem_driver(monkeypatch, lambda argv, timeout_seconds: issued.append(argv[-1]) or "")

    driver.clear("edge", "eth0")

    assert issued == [
        "if tc qdisc del dev eth0 root 2>/dev/null; then printf 'restored %s\\n' \"$(jq -n now)\" "
        ">> /srv/testbed/netem/eth0.window; fi; true"
    ], "the warden may already have lifted it, and only whoever lifted it knows when"


def test_a_stamp_without_a_time_fails_the_cycle(monkeypatch) -> None:
    driver = a_netem_driver(monkeypatch, lambda argv, timeout_seconds: "impaired \nrestored 1787572806.75\n")

    with pytest.raises(drivers.CommandFailed, match="unreadable window stamp 'impaired '"):
        driver.observed_window("edge", "eth0")


TRAFFIC_ROLE_LABEL = "testbed.thesis.uio.no/traffic-role"
INVENTORY_HOSTS = (
    ("unit-cloud-1", "cloud", "debian", None, "10.0.0.1"),
    ("unit-edge-1", "edge", "root", "sender", "10.0.0.2"),
    ("unit-edge-2", "edge", "root", "receiver", "10.0.0.3"),
)


def static_host_entry(role: str, ssh_user: str, traffic_role: str | None) -> dict:
    entry = {"ansible_user": ssh_user, "testbed_role": role}
    if role == "edge":
        entry["testbed_data_interface"] = "eth0"
    entry["testbed_labels"] = {} if traffic_role is None else {TRAFFIC_ROLE_LABEL: traffic_role}
    return entry


def write_inventory(directory: Path) -> Path:
    inventory = directory / "infra/ansible/inventory"
    inventory.mkdir(parents=True)

    children: dict[str, dict] = {}
    for name, role, ssh_user, traffic_role, _ in INVENTORY_HOSTS:
        hosts = children.setdefault(role, {"hosts": {}})["hosts"]
        hosts[name] = static_host_entry(role, ssh_user, traffic_role)
    addresses = {name: {"ansible_host": address} for name, _, _, _, address in INVENTORY_HOSTS}

    (inventory / "unit.static.yaml").write_text(yaml.safe_dump({"all": {"children": children}}))
    (inventory / "unit.addresses.yaml").write_text(yaml.safe_dump({"all": {"hosts": addresses}}))
    return directory


def test_the_environment_is_wired_from_the_generated_inventory(tmp_path: Path) -> None:
    environment = load_environment(write_inventory(tmp_path), "unit")

    assert environment.cloud_node == "unit-cloud-1"
    assert environment.data_interface_of("unit-edge-1") == "eth0"
    assert environment.node_with_traffic_role("sender") == "unit-edge-1"
    assert environment.node_with_traffic_role("receiver") == "unit-edge-2"
    assert environment.jump_host == "debian@10.0.0.1"


def test_the_traffic_driver_reaches_the_edge_nodes_through_the_cloud_node(tmp_path: Path) -> None:
    environment = load_environment(write_inventory(tmp_path), "unit")
    traffic = environment.traffic_driver(
        MgenTraffic(script="constant-udp.mgn", protocol="UDP", duration_seconds=60), "unit-run"
    )
    netem = environment.disruptors(now=FrozenClock(), sleep=lambda seconds: None)["partition"].netem

    assert traffic.shell.jump_host == environment.jump_host
    assert netem.shell.jump_host == environment.jump_host
    assert traffic.sender_node == "unit-edge-1"
    assert traffic.receiver_node == "unit-edge-2"

    runner = environment.runner(
        load_plan(write_plan(tmp_path, MINIMAL_PLAN)), "unit-run", FrozenClock(), lambda seconds: None
    )
    assert runner.node_metrics_collector.nodes == ("unit-edge-1", "unit-edge-2")


def test_an_environment_without_an_address_file_says_what_to_run(tmp_path: Path) -> None:
    with pytest.raises(WiringError, match="testbed generate"):
        load_environment(tmp_path, "unit")


def test_a_missing_traffic_role_names_the_environment() -> None:
    environment = an_environment(node_by_traffic_role={"sender": "unit-edge-1"})

    with pytest.raises(WiringError, match="unit topology declares no node"):
        environment.node_with_traffic_role("receiver")


def test_reachability_is_never_answered_by_a_multiplexed_connection(monkeypatch) -> None:

    issued: list[list[str]] = []
    driver = a_netem_driver(monkeypatch, lambda argv, timeout_seconds: issued.append(argv) or "")

    driver.clear("edge", "eth0")

    assert "ControlMaster=no" in issued[0], (
        "an open multiplexed connection answers even while the node is partitioned, "
        "so the probe would report a node reachable that is not"
    )
    assert "ControlPath=none" in issued[0]


def test_the_reachability_probe_has_its_own_short_deadline(monkeypatch) -> None:
    timeouts: list[int] = []

    def record(argv: list[str], timeout_seconds: int) -> str:
        timeouts.append(timeout_seconds)
        return ""

    driver = a_netem_driver(monkeypatch, record, jump_host="debian@10.0.0.1", settle_seconds=0)

    with pytest.raises(drivers.CommandFailed):
        driver.apply("edge", "eth0", FULL_PARTITION, 20)

    assert timeouts[-1] < 20, (
        "ConnectTimeout only bounds the first hop, so a probe through a jump host hangs for the "
        "whole partition and then succeeds, reporting a node reachable that was cut off"
    )


def test_the_jump_host_itself_is_reached_without_jumping(monkeypatch) -> None:
    commands: list[list[str]] = []

    def record(argv: list[str], timeout_seconds: int) -> str:
        commands.append(argv)
        return ""

    monkeypatch.setattr(drivers, "run_command", record)
    shell = a_remote_shell("cloud", "edge", jump_host="root@10.0.0.2")

    shell.read("cloud", "true")
    shell.read("edge", "true")

    assert not any("ProxyJump=root@10.0.0.2" in option for option in commands[0]), (
        "ssh refuses a jump host that is the target with 'jumphost loop', so every "
        "kubectl call from the arm guard fails before traffic starts"
    )
    assert "ProxyJump=root@10.0.0.2" in commands[1]


def test_the_cycle_window_is_the_one_the_node_stamped(tmp_path: Path) -> None:
    clock = FrozenClock()

    class SlowToConfirmDriver(RecordingImpairmentDriver):
        def apply(
            self,
            node_name: str,
            interface: str,
            impairment: Impairment,
            restore_after_seconds: int,
        ) -> None:
            super().apply(node_name, interface, impairment, restore_after_seconds)
            clock.advance(3)

    driver = SlowToConfirmDriver()
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))
    record = build_runner(driver, RecordingTrafficDriver(), clock).run(plan, str(tmp_path / "logs"))

    cycle = record.cycles[-1]
    assert (cycle.impaired_at, cycle.recovered_at) == driver.window, (
        "the orchestrator only knows when it asked and how long the warden should wait; the node "
        "knows when netem took effect and when it was lifted"
    )
    assert driver.calls.index(("observed_window", cycle.target_node, "eth0")) > driver.calls.index(
        ("clear", cycle.target_node, "eth0")
    ), "a partitioned node cannot be asked for its window until the link is back"


def test_a_run_whose_traffic_never_arrives_is_refused(tmp_path: Path) -> None:
    impairment_driver = RecordingImpairmentDriver()
    traffic_driver = RecordingTrafficDriver(packets_the_receiver_sees=0)
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))

    with pytest.raises(TrafficNeverArrived, match="the service path is already broken"):
        build_runner(impairment_driver, traffic_driver, FrozenClock()).run(plan, str(tmp_path))

    assert not [call for call in impairment_driver.calls if call[0] == "apply"], (
        "impairing a path that already carries nothing measures the path, not the impairment"
    )


def test_a_node_with_an_empty_spool_refuses_to_pass_as_zero_cost(monkeypatch) -> None:
    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: "")
    collector = a_collector("metrics", require_samples=True)

    with pytest.raises(drivers.CommandFailed, match="would report no cost at all"):
        collector.collect("/tmp/run", {"edge": 0})


@pytest.mark.parametrize("role", ["metrics", "convergence"])
def test_marking_the_run_start_empties_the_spool_so_idle_samples_never_pile_up(
    monkeypatch, tmp_path, role
) -> None:
    commands: list[str] = []

    def record(argv: list[str], timeout_seconds: int) -> str:
        command = argv[-1]
        commands.append(command)
        if command.startswith("[ ! -f "):
            return "37\n"
        if command.startswith("ls -l"):
            return "4096\n"
        return "a sample line\n"

    monkeypatch.setattr(drivers, "run_command", record)
    collector = a_collector(role)
    spool_path = shlex.quote(collector.spool_path)

    marks = collector.mark()
    collector.collect(str(tmp_path), marks)

    assert f": > {spool_path}; ls -l {spool_path}" in commands[0], (
        "the samplers write every few seconds while the testbed sits idle between runs, so the "
        "spool is emptied when a run starts instead of carrying weeks of samples no run reads"
    )
    assert marks == {"edge": 37}
    assert any(command.startswith("tail -c +38 ") for command in commands), (
        "a sample can land between emptying the spool and measuring it, and it predates the run"
    )
    assert not any(command.startswith("cat ") for command in commands)


@pytest.mark.parametrize("role", ["metrics", "convergence"])
def test_a_spool_the_cap_emptied_during_the_run_fails_the_run(monkeypatch, tmp_path, role) -> None:
    monkeypatch.setattr(
        drivers, "run_command", lambda argv, timeout_seconds: "12\n" if "ls -l" in argv[-1] else "late line\n"
    )
    collector = a_collector(role)

    with pytest.raises(drivers.CommandFailed, match="held 5000 when the run started"):
        collector.collect(str(tmp_path), {"edge": 5000})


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

    issued: list[str] = []
    driver = a_spooled_mgen_driver(monkeypatch, lambda argv, timeout_seconds: issued.append(argv[-1]) or "")

    driver.start("constant-udp.mgn", 60)

    assert any(command.startswith(": >") for command in issued), (
        "mgen appends to the receiver log, and sequence numbers restart every run, so an "
        "untruncated log lets a previous run's packet count as this run's delivery"
    )


def test_a_run_refuses_to_measure_a_sender_that_belongs_to_another_run(tmp_path: Path) -> None:
    class ReceiverHearsSomeoneElse(RecordingTrafficDriver):
        def packets_sent(self) -> int:
            return 0

    clock = FrozenClock()
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))

    with pytest.raises(TrafficNeverArrived, match="another run is still transmitting"):
        build_runner(RecordingImpairmentDriver(), ReceiverHearsSomeoneElse(), clock).run(plan, str(tmp_path))


def test_a_sender_that_will_not_fall_silent_stops_the_run_before_it_starts(monkeypatch) -> None:
    def always_transmitting(argv: list[str], timeout_seconds: int) -> str:
        return "4711\n" if drivers.MGEN_PROCESS_QUERY in argv[-1] else ""

    monkeypatch.setattr(drivers.time, "sleep", lambda seconds: None)
    driver = a_spooled_mgen_driver(
        monkeypatch, always_transmitting, seconds_to_wait_for_the_sender_to_fall_silent=2
    )

    with pytest.raises(drivers.CommandFailed, match="belongs to an earlier run"):
        driver.start("constant-udp.mgn", 60)
