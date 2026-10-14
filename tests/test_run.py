from __future__ import annotations

import shlex
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from orchestrator import remote, run
from orchestrator.remote import (
    CommandFailed,
    Environment,
    RunError,
    Traffic,
    load_environment,
    netem_apply,
    netem_clear,
    netem_window,
    spool_collect,
    spool_mark,
)
from orchestrator.run import churn_disrupt, observe_cluster, only_ready_pod, require_arm, run_experiment

CLOUD, SENDER, RECEIVER = "cloud", "edge-1", "edge-2"
IMAGE = "ghcr.io/vuhnger/mgen:0.10.0"
REVISION = "main@sha1:abc123"
OLD_POD = ("uid-old", "mgen-receiver-old", "10.42.1.9", "True")
NEW_POD = ("uid-new", "mgen-receiver-new", "10.42.1.10", "True")
PENDING_POD = ("uid-new", "mgen-receiver-new", "", "")
PARTITION = {
    "kind": "partition",
    "target_node": RECEIVER,
    "recover_seconds": 5,
    "hold_seconds": 5,
    "delay_ms": 0,
    "jitter_ms": 0,
    "loss_percent": 100.0,
}
CHURN = {"kind": "pod-churn", "target_node": RECEIVER, "recover_seconds": 5, "ready_timeout_seconds": 30}
IDLE = {"kind": "none"}


def a_plan(**overrides) -> dict:
    return {
        "name": "unit",
        "environment": "unit",
        "arm": "edgemesh",
        "traffic": {"kind": "mgen", "protocol": "UDP", "duration_seconds": 60, "script": "constant-udp.mgn"},
        "cycles": [PARTITION],
        "repetitions": 2,
        "baseline_seconds": 0,
        **overrides,
    }


def a_cycle(loss: float = 100.0, delay: int = 0, jitter: int = 0, hold: int = 30) -> dict:
    return {**PARTITION, "loss_percent": loss, "delay_ms": delay, "jitter_ms": jitter, "hold_seconds": hold}


def an_environment() -> Environment:
    nodes = (CLOUD, SENDER, RECEIVER)
    return Environment(
        name="unit",
        ssh_user_by_node=dict.fromkeys(nodes, "root"),
        address_by_node={node: f"10.0.0.{number}" for number, node in enumerate(nodes, start=1)},
        data_interface_by_node={SENDER: "eth0", RECEIVER: "eth0"},
        node_by_traffic_role={"sender": SENDER, "receiver": RECEIVER},
        cloud_node=CLOUD,
        edge_nodes=(SENDER, RECEIVER),
    )


class Clock:
    def __init__(self) -> None:
        self.current = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)
        self.started = self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)

    def monotonic(self) -> float:
        return (self.current - self.started).total_seconds()


@pytest.fixture
def clock(monkeypatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(time, "sleep", fake.advance)
    monkeypatch.setattr(time, "monotonic", fake.monotonic)
    monkeypatch.setattr(remote, "now", lambda: fake.current)
    return fake


class Shell:
    def __init__(self, answer) -> None:
        self.answer = answer
        self.calls: list[tuple[list[str], int]] = []

    def __call__(self, argv: list[str], timeout: int) -> str:
        self.calls.append((argv, timeout))
        return self.answer(argv[-1])

    @property
    def commands(self) -> list[str]:
        return [argv[-1] for argv, _ in self.calls]


@pytest.fixture
def shell(monkeypatch):
    def install(answer=lambda command: "") -> Shell:
        installed = Shell(answer)
        monkeypatch.setattr(remote, "run_command", installed)
        return installed

    return install


def a_state(**overrides) -> dict:
    return {
        "desired": 3,
        "ready": 3,
        "running": [],
        "host_network": False,
        "revision": REVISION,
        "image": IMAGE,
        **overrides,
    }


@pytest.mark.parametrize(
    ("arm", "state", "message"),
    [
        ("edgemesh", a_state(ready=0), "only 0 of 3 edgemesh-agents are ready"),
        ("edgemesh", a_state(desired=0, ready=0), "no edgemesh-agent DaemonSet is deployed"),
        ("edgemesh", a_state(host_network=True), "receiver deployment is on the host network"),
        ("direct", a_state(host_network=False), "receiver deployment is on the pod network"),
        ("platform-less", a_state(host_network=True), "DaemonSet with 3 agents is still deployed"),
        (
            "platform-less",
            a_state(desired=0, ready=0, running=[RECEIVER], host_network=True),
            "still running on \\['edge-2'\\]",
        ),
    ],
)
def test_a_cluster_that_does_not_match_the_arm_is_refused(arm: str, state: dict, message: str) -> None:
    with pytest.raises(RunError, match=message):
        require_arm({"name": "plan", "arm": arm}, state)


@pytest.mark.parametrize(
    ("arm", "state"),
    [
        ("edgemesh", a_state()),
        ("direct", a_state(host_network=True)),
        ("platform-less", a_state(desired=0, ready=0, host_network=True)),
    ],
)
def test_a_cluster_shaped_like_the_arm_is_accepted(arm: str, state: dict) -> None:
    require_arm({"name": "plan", "arm": arm}, state)


def a_healthy_cluster(command: str) -> str:
    if "get daemonset edgemesh-agent" in command:
        return "'3 3'"
    if "hostNetwork" in command:
        return "''"
    if "get gitrepository" in command:
        return f"'{REVISION}'"
    if "containers[0].image" in command:
        return f"'{IMAGE}'"
    if "pgrep -x edgemesh-agent" in command:
        return "running\n"
    raise AssertionError(f"unexpected command {command}")


def test_the_cluster_is_read_for_agents_network_revision_and_image(shell) -> None:
    shell(a_healthy_cluster)

    assert observe_cluster(an_environment()) == a_state(running=[SENDER, RECEIVER])


def test_a_daemonset_reported_missing_is_read_as_no_edgemesh(shell) -> None:
    def without_edgemesh(command: str) -> str:
        if "get daemonset edgemesh-agent" in command:
            raise CommandFailed('daemonsets.apps "edgemesh-agent" NotFound', exit_code=1)
        return "absent\n" if "pgrep" in command else "'true'" if "hostNetwork" in command else "''"

    shell(without_edgemesh)

    state = observe_cluster(an_environment())

    assert (state["desired"], state["ready"], state["running"], state["host_network"]) == (0, 0, [], True)


@pytest.mark.parametrize(
    ("exit_code", "message"),
    [(255, "No route to host"), (1, "Unauthorized")],
)
def test_an_unreachable_node_or_other_kubectl_error_is_not_read_as_no_edgemesh(
    shell, exit_code: int, message: str
) -> None:
    def failing(command: str) -> str:
        raise CommandFailed(message, exit_code=exit_code)

    shell(failing)

    with pytest.raises(CommandFailed, match=message):
        observe_cluster(an_environment())


def test_a_missing_revision_leaves_the_field_empty_rather_than_failing_the_run(shell) -> None:
    def without_flux(command: str) -> str:
        if "get gitrepository" in command:
            raise CommandFailed('gitrepositories "flux-system" NotFound', exit_code=1)
        return a_healthy_cluster(command)

    shell(without_flux)

    state = observe_cluster(an_environment())

    assert (state["revision"], state["image"]) == (None, IMAGE)


class Pods:
    def __init__(self, listings: list[list[tuple[str, ...]]]) -> None:
        self.listings = listings
        self.commands: list[str] = []

    def __call__(self, command: str) -> str:
        self.commands.append(command)
        if "get pods" not in command:
            return ""
        pods = self.listings.pop(0) if len(self.listings) > 1 else self.listings[0]
        return "".join("\t".join(pod) + "\n" for pod in pods)

    @property
    def deletions(self) -> list[str]:
        return [command for command in self.commands if "delete pod" in command]


def test_a_churn_recovery_is_stamped_when_the_new_pod_is_ready_not_when_it_was_deleted(shell, clock) -> None:
    terminating = ("uid-old", "mgen-receiver-old", "10.42.1.9", "False")
    pods = Pods([[OLD_POD], [terminating], [terminating, PENDING_POD], [PENDING_POD], [NEW_POD]])
    shell(pods)

    began_at, ended_at = churn_disrupt(an_environment(), CHURN)

    assert [command.split("delete pod")[1] for command in pods.deletions] == [
        " mgen-receiver-old --wait=false"
    ]
    assert (ended_at - began_at).total_seconds() == 8.0


@pytest.mark.parametrize(
    ("listing", "message"),
    [
        ([("uid-old", "mgen-receiver-old", "10.42.1.9", "False")], "0 ready pods"),
        ([PENDING_POD], "0 ready pods"),
        ([OLD_POD, NEW_POD], "2 ready pods"),
    ],
)
def test_churn_refuses_unless_exactly_one_ready_receiver_pod_is_on_the_node(
    shell, clock, listing: list, message: str
) -> None:
    pods = Pods([listing])
    shell(pods)

    with pytest.raises(RunError, match=message):
        churn_disrupt(an_environment(), CHURN)

    assert pods.deletions == []


@pytest.mark.parametrize(
    "listings", [[[OLD_POD], [("uid-new", "mgen-receiver-new", "", "False")]], [[OLD_POD]]]
)
def test_a_pod_that_never_comes_back_or_the_old_pod_ready_again_fails_the_cycle(
    shell, clock, listings: list
) -> None:
    shell(Pods(listings))

    with pytest.raises(RunError, match="within 30s"):
        churn_disrupt(an_environment(), CHURN)


def test_restoring_after_churn_deletes_nothing(shell) -> None:
    pods = Pods([[NEW_POD]])
    shell(pods)

    assert only_ready_pod(an_environment(), RECEIVER) == ("uid-new", "mgen-receiver-new")
    assert pods.deletions == []


class World:
    def __init__(self, monkeypatch, clock: Clock, **settings) -> None:
        self.clock = clock
        self.received, self.step, self.keeps, self.apply_error = 1, 1, True, None
        for name, value in settings.items():
            setattr(self, name, value)
        self.apply_advance = 0
        self.calls: list[tuple] = []
        self.window: tuple[datetime, datetime] | None = None
        self.state = a_state()
        self.emitted = 0
        self.started = False
        world = self

        class FakeTraffic:
            def __init__(self, env, traffic, run_id) -> None:
                pass

            def start(self, script, duration) -> None:
                world.started = True
                world.calls.append(("start",))

            def stop(self) -> None:
                world.calls.append(("stop",))

            def sent(self) -> int:
                if world.started and (world.keeps or world.emitted == 0):
                    world.emitted += world.step
                return world.emitted

            def received(self) -> int:
                return world.received if world.started else 0

            def collect(self, directory) -> list[str]:
                world.calls.append(("collect_logs",))
                return [f"{directory}/sender.log"]

        monkeypatch.setattr(run, "Traffic", FakeTraffic)
        monkeypatch.setattr(run, "observe_cluster", lambda env: self.state)
        monkeypatch.setattr(run, "netem_apply", self.netem_apply)
        monkeypatch.setattr(
            run, "netem_clear", lambda env, node, interface: self.calls.append(("clear", node))
        )
        monkeypatch.setattr(run, "netem_window", self.netem_window)
        monkeypatch.setattr(run, "spool_mark", lambda env, nodes, path: dict.fromkeys(nodes, 0))
        monkeypatch.setattr(run, "spool_collect", self.spool_collect)

    def netem_apply(self, env, node, interface, cycle) -> None:
        self.calls.append(("apply", node, interface))
        if self.apply_error:
            raise self.apply_error
        began = self.clock.current + timedelta(milliseconds=250)
        self.window = (began, began + timedelta(seconds=cycle["hold_seconds"], milliseconds=500))
        self.clock.advance(self.apply_advance)

    def netem_window(self, env, node, interface):
        self.calls.append(("window", node))
        return self.window

    def spool_collect(self, env, path, marks, directory, require_samples=False):
        self.calls.append(("collect", Path(path).stem))
        return [f"{directory}/{Path(path).stem}.ndjson"]

    def applied(self) -> list[tuple]:
        return [call for call in self.calls if call[0] == "apply"]


def test_the_arm_is_checked_before_any_traffic_is_started(monkeypatch, clock, tmp_path) -> None:
    world = World(monkeypatch, clock)

    with pytest.raises(RunError, match="'direct' arm"):
        run_experiment(an_environment(), a_plan(arm="direct"), "unit", str(tmp_path))

    assert world.calls == []


def test_a_run_impairs_once_per_repetition_and_records_where_and_under_what_it_ran(
    monkeypatch, clock, tmp_path
) -> None:
    world = World(monkeypatch, clock)

    record = run_experiment(an_environment(), a_plan(), "unit", str(tmp_path))

    assert len(world.applied()) == len(record["cycles"]) == 2
    assert [call[0] for call in world.calls if call[0] in ("start", "stop", "collect_logs")] == [
        "start",
        "stop",
        "collect_logs",
    ]
    assert ("collect", "metrics") in world.calls
    assert record["collected_node_metrics"] == [f"{tmp_path}/metrics.ndjson"]
    assert record["collected_convergence"] == [f"{tmp_path}/convergence.ndjson"]
    assert {cycle["kind"] for cycle in record["cycles"]} == {"partition"}
    assert all(cycle["recovery_observed"] for cycle in record["cycles"])
    assert (record["arm"], record["traffic_kind"], record["protocol"]) == ("edgemesh", "mgen", "UDP")
    assert (record["git_revision"], record["edge_image_tag"]) == (REVISION, IMAGE)


def test_an_idle_run_starts_no_traffic_and_still_collects_cost(monkeypatch, clock, tmp_path) -> None:
    world = World(monkeypatch, clock)
    plan = a_plan(traffic=IDLE, cycles=[], baseline_seconds=30)

    record = run_experiment(an_environment(), plan, "unit", str(tmp_path))

    assert [call[0] for call in world.calls] == ["collect", "collect"]
    assert (record["traffic_kind"], record["protocol"], record["collected_logs"]) == ("none", None, [])
    assert record["collected_node_metrics"]
    assert (record["finished_at"] - record["started_at"]).total_seconds() == 30.0


def test_a_probe_run_starts_no_mgen_sender_and_is_not_guarded_for_packets(
    monkeypatch, clock, tmp_path
) -> None:
    world = World(monkeypatch, clock, received=0, step=0)
    plan = a_plan(traffic={"kind": "probe", "protocol": "UDP", "duration_seconds": 60})

    record = run_experiment(an_environment(), plan, "unit", str(tmp_path))

    assert ("collect_logs",) in world.calls
    assert record["traffic_kind"] == "probe"


def test_a_churn_cycle_is_recorded_with_the_time_the_replacement_became_ready(
    monkeypatch, shell, clock, tmp_path
) -> None:
    pods = Pods([[OLD_POD], [("uid-old", "mgen-receiver-old", "10.42.1.9", "False")], [NEW_POD]])
    shell(pods)
    world = World(monkeypatch, clock)

    record = run_experiment(an_environment(), a_plan(cycles=[CHURN], repetitions=1), "unit", str(tmp_path))

    cycle = record["cycles"][0]
    assert (cycle["kind"], cycle["recovery_observed"]) == ("pod-churn", True)
    assert (cycle["recovered_at"] - cycle["impaired_at"]).total_seconds() == 4.0
    assert len(pods.deletions) == 1
    assert world.applied() == []


def test_the_cycle_window_is_the_one_the_node_stamped(monkeypatch, clock, tmp_path) -> None:
    world = World(monkeypatch, clock)
    world.apply_advance = 3

    record = run_experiment(an_environment(), a_plan(), "unit", str(tmp_path))

    cycle = record["cycles"][-1]
    assert (cycle["impaired_at"], cycle["recovered_at"]) == world.window
    assert world.calls.index(("window", RECEIVER)) > world.calls.index(("clear", RECEIVER))


def test_a_baseline_is_measured_before_the_first_impairment(monkeypatch, clock, tmp_path) -> None:
    World(monkeypatch, clock)

    record = run_experiment(an_environment(), a_plan(baseline_seconds=45), "unit", str(tmp_path))

    first = min(cycle["impaired_at"] for cycle in record["cycles"])
    assert (first - record["started_at"]).total_seconds() >= 45


def test_the_run_stops_the_sender_when_a_cycle_raises(monkeypatch, clock, tmp_path) -> None:
    world = World(monkeypatch, clock, apply_error=RuntimeError("ssh unreachable"))

    with pytest.raises(RuntimeError, match="ssh unreachable"):
        run_experiment(an_environment(), a_plan(), "unit", str(tmp_path))

    assert ("stop",) in world.calls


@pytest.mark.parametrize(
    ("received", "message"),
    [(0, "the service path is already broken"), (1, "another run is still transmitting")],
)
def test_a_run_whose_traffic_never_arrives_is_refused_before_any_impairment(
    monkeypatch, clock, tmp_path, received: int, message: str
) -> None:
    world = World(monkeypatch, clock, received=received, step=0)

    with pytest.raises(RunError, match=message):
        run_experiment(an_environment(), a_plan(), "unit", str(tmp_path))

    assert world.applied() == []


def test_a_run_is_refused_when_the_sender_stops_partway_through(monkeypatch, clock, tmp_path) -> None:
    world = World(monkeypatch, clock, keeps=False)

    with pytest.raises(RunError, match="the flow died"):
        run_experiment(an_environment(), a_plan(), "unit", str(tmp_path))

    assert ("stop",) in world.calls
    assert ("collect_logs",) not in world.calls
    assert ("collect", "metrics") not in world.calls


def a_traffic(kind: str = "mgen", protocol: str = "UDP") -> Traffic:
    return Traffic(an_environment(), {"kind": kind, "protocol": protocol}, "probe-42")


def test_the_sender_count_only_counts_packets_of_the_plans_protocol(shell) -> None:
    issued = shell(lambda command: "0")

    a_traffic(protocol="TCP").sent()

    assert any("SEND proto>TCP" in command for command in issued.commands)


def test_the_probe_request_is_written_to_the_sender_nodes_spool(shell) -> None:
    issued = shell()

    a_traffic("probe").start("", 90)

    assert any(
        "cat > /srv/testbed/probe/request <<'REQUEST'\nprobe-42\nconstant\n90\n" in c for c in issued.commands
    )


def test_the_probe_spool_is_collected_as_the_sender_probe_file(shell, tmp_path: Path) -> None:
    issued = shell(lambda command: '{"ok": true}\n')

    written = a_traffic("probe").collect(str(tmp_path))

    assert written == [str(tmp_path / f"{SENDER}.probe.ndjson")]
    assert (tmp_path / f"{SENDER}.probe.ndjson").read_text() == '{"ok": true}\n'
    assert any("cat /srv/testbed/probe/probe-42.ndjson" in command for command in issued.commands)


def test_the_receiver_log_starts_empty_so_an_older_run_cannot_be_counted(shell, clock) -> None:
    issued = shell()

    a_traffic().start("constant-udp.mgn", 60)

    assert any(command.startswith(": >") for command in issued.commands)


def test_a_sender_that_will_not_fall_silent_stops_the_run_before_it_starts(shell, clock) -> None:
    shell(lambda command: "4711\n" if "pgrep -x mgen" in command else "")

    with pytest.raises(CommandFailed, match="belongs to an earlier run"):
        a_traffic().start("constant-udp.mgn", 60)


@pytest.mark.parametrize(
    ("answer", "cycle", "message"),
    [
        (lambda command: "impaired\n", a_cycle(), "still answers management traffic"),
        (lambda command: "netem\n", a_cycle(hold=20), "still impaired from an earlier cycle"),
        (lambda command: "fq_codel", a_cycle(hold=10), "leaves no room to confirm itself"),
    ],
)
def test_a_partition_that_cannot_be_confirmed_is_refused(shell, clock, answer, cycle, message) -> None:
    shell(answer)

    with pytest.raises(CommandFailed, match=message):
        netem_apply(an_environment(), SENDER, "eth0", cycle)


@pytest.mark.parametrize(("exit_code", "message"), [(None, "no route to host"), (127, "not found")])
def test_a_node_that_fails_to_take_the_impairment_is_not_mistaken_for_a_partition(
    shell, clock, exit_code: int | None, message: str
) -> None:
    def failing(command: str) -> str:
        if "netem-hold" in command:
            raise CommandFailed(message, exit_code=exit_code)
        return "fq_codel"

    shell(failing)

    with pytest.raises(CommandFailed, match=message):
        netem_apply(an_environment(), SENDER, "eth0", a_cycle(loss=1.0, delay=50, jitter=5))


@pytest.mark.parametrize(
    ("cycle", "expected"),
    [
        (a_cycle(loss=50.0), "/usr/local/bin/netem-hold eth0 30 loss 50.0%"),
        (
            a_cycle(loss=0.0, delay=100, jitter=10, hold=45),
            "/usr/local/bin/netem-hold eth0 45 delay 100ms 10ms",
        ),
    ],
)
def test_the_node_is_handed_the_hold_and_the_impairment_and_schedules_its_own_restore(
    shell, clock, cycle: dict, expected: str
) -> None:
    issued = shell()

    netem_apply(an_environment(), SENDER, "eth0", cycle)

    assert next(command for command in issued.commands if "netem-hold" in command) == expected


def test_reachability_is_asked_without_multiplexing_and_with_its_own_short_deadline(shell, clock) -> None:
    issued = shell()

    with pytest.raises(CommandFailed):
        netem_apply(an_environment(), SENDER, "eth0", a_cycle(hold=20))

    assert "ControlMaster=no" in issued.calls[0][0]
    assert "ControlPath=none" in issued.calls[0][0]
    assert issued.calls[-1][1] < 20


def test_the_jump_host_itself_is_reached_without_jumping(shell) -> None:
    issued = shell()
    env = an_environment()

    env.ssh(CLOUD, "true")
    env.ssh(SENDER, "true")

    assert not any("ProxyJump" in option for option in issued.calls[0][0])
    assert "ProxyJump=root@10.0.0.1" in issued.calls[1][0]


def test_the_window_is_read_from_the_stamps_the_node_wrote(shell) -> None:
    shell(lambda command: "impaired 1787572801.25\nrestored 1787572806.75\n")

    impaired_at, restored_at = netem_window(an_environment(), SENDER, "eth0")

    assert impaired_at == datetime(2026, 8, 24, 12, 0, 1, 250000, tzinfo=UTC)
    assert (restored_at - impaired_at).total_seconds() == 5.5


@pytest.mark.parametrize(
    ("stamps", "message"),
    [
        ("impaired 1787572801.25\n", "'restored'"),
        ("impaired \nrestored 1787572806.75\n", "unreadable window stamp 'impaired '"),
    ],
)
def test_a_window_the_node_never_closed_or_stamped_badly_fails_the_cycle(
    shell, clock, stamps: str, message: str
) -> None:
    shell(lambda command: stamps)

    with pytest.raises(CommandFailed, match=message):
        netem_window(an_environment(), SENDER, "eth0")


def test_lifting_the_impairment_stamps_the_window_only_when_netem_was_still_there(shell, clock) -> None:
    issued = shell()

    netem_clear(an_environment(), SENDER, "eth0")

    assert issued.commands == [
        "if tc qdisc del dev eth0 root 2>/dev/null; then printf 'restored %s\\n' \"$(jq -n now)\" "
        ">> /srv/testbed/netem/eth0.window; fi; true"
    ]


@pytest.mark.parametrize("path", ["/srv/testbed/metrics.ndjson", "/srv/testbed/convergence.ndjson"])
def test_marking_empties_the_spool_and_only_the_bytes_after_the_mark_are_copied(
    shell, tmp_path: Path, path: str
) -> None:
    def answer(command: str) -> str:
        return (
            "37\n"
            if command.startswith("[ ! -f ")
            else "4096\n"
            if command.startswith("ls -l")
            else "a sample\n"
        )

    issued = shell(answer)
    env = an_environment()

    marks = spool_mark(env, (SENDER,), path)
    written = spool_collect(env, path, marks, str(tmp_path))

    assert f": > {shlex.quote(path)}; ls -l {shlex.quote(path)}" in issued.commands[0]
    assert marks == {SENDER: 37}
    assert any(command.startswith("tail -c +38 ") for command in issued.commands)
    stem = Path(path).stem
    assert written == [str(tmp_path / f"{SENDER}.{stem}.ndjson")]
    assert Path(written[0]).read_text() == "a sample\n"


@pytest.mark.parametrize("path", ["/srv/testbed/metrics.ndjson", "/srv/testbed/convergence.ndjson"])
def test_a_spool_the_cap_emptied_during_the_run_fails_the_run(shell, tmp_path: Path, path: str) -> None:
    shell(lambda command: "12\n" if "ls -l" in command else "late line\n")

    with pytest.raises(CommandFailed, match="held 5000 when the run started"):
        spool_collect(an_environment(), path, {SENDER: 5000}, str(tmp_path))


def test_a_node_with_an_empty_spool_refuses_to_pass_as_zero_cost(shell, tmp_path: Path) -> None:
    shell()

    with pytest.raises(CommandFailed, match="would report no cost at all"):
        spool_collect(an_environment(), "/srv/testbed/metrics.ndjson", {SENDER: 0}, str(tmp_path), True)


def write_inventory(directory: Path) -> Path:
    hosts = (
        ("unit-cloud-1", "cloud", "debian", None, "10.0.0.1"),
        ("unit-edge-1", "edge", "root", "sender", "10.0.0.2"),
        ("unit-edge-2", "edge", "root", "receiver", "10.0.0.3"),
    )
    children: dict[str, dict] = {}
    for name, role, user, traffic_role, _ in hosts:
        entry = {"ansible_user": user, "testbed_role": role, "testbed_labels": {}}
        if role == "edge":
            entry["testbed_data_interface"] = "eth0"
            entry["testbed_labels"] = {"testbed.thesis.uio.no/traffic-role": traffic_role}
        children.setdefault(role, {"hosts": {}})["hosts"][name] = entry
    inventory = directory / "infra/ansible/inventory"
    inventory.mkdir(parents=True)
    (inventory / "unit.static.yaml").write_text(yaml.safe_dump({"all": {"children": children}}))
    addresses = {name: {"ansible_host": address} for name, _, _, _, address in hosts}
    (inventory / "unit.addresses.yaml").write_text(yaml.safe_dump({"all": {"hosts": addresses}}))
    return directory


def test_the_environment_is_loaded_from_the_generated_inventory(tmp_path: Path) -> None:
    environment = load_environment(write_inventory(tmp_path), "unit")

    assert environment.cloud_node == "unit-cloud-1"
    assert environment.edge_nodes == ("unit-edge-1", "unit-edge-2")
    assert environment.data_interface_of("unit-edge-1") == "eth0"
    assert environment.node_with_traffic_role("receiver") == "unit-edge-2"
    assert environment.jump_host == "debian@10.0.0.1"


def test_an_environment_without_an_address_file_says_what_to_run(tmp_path: Path) -> None:
    with pytest.raises(RunError, match="testbed generate"):
        load_environment(tmp_path, "unit")


def test_a_missing_traffic_role_names_the_environment() -> None:
    environment = an_environment()
    environment.node_by_traffic_role.pop("receiver")

    with pytest.raises(RunError, match="unit topology declares no node"):
        environment.node_with_traffic_role("receiver")
