from __future__ import annotations

import contextlib
import json
import shutil
import signal
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from conftest import UNIT_ADDRESSES, UNIT_TOPOLOGY, a_cluster_in_good_state, an_object
from testbed import cluster
from testbed.__main__ import main
from testbed.cluster import CommandFailed, RunError
from testbed.config import ADDRESSES_FILE, Experiment, PodChurn
from testbed.preflight import TRAFFIC_JOB
from testbed.run import (
    GUARD_TIMEOUT,
    _churn,
    job_seconds,
    repository_failures,
    run_experiment,
    traffic_job,
)

ROOT = Path(__file__).resolve().parents[1]
SPOOL = ROOT / "workloads" / "service-probe" / "testdata" / "spool"
COMMIT = "abc123def"
TAG = "sha-0123abc"
NAMESPACE = "testbed-system"
PROBE_IMAGE = f"ghcr.io/vuhnger/service-probe:{TAG}"
PARTITION = {"kind": "partition", "node": "edge-2", "hold_seconds": 30, "recover_seconds": 5}
PROBE_RUN = {
    "stack": "edgemesh",
    "traffic": "probe",
    "repetitions": 2,
    "baseline_seconds": 10,
    "fault": PARTITION,
}
MGEN_RUN = {**PROBE_RUN, "traffic": "mgen", "repetitions": 1}
IDLE_RUN = {"stack": "edgemesh", "traffic": "none", "baseline_seconds": 60}
SENT = "12:00:{:02d}.000000 SEND proto>UDP flow>1 seq>{} srcPort>51920 dst>10.43.232.8/5001 size>1024\n"
RECEIVED = (
    "12:00:{:02d}.000000 RECV proto>UDP flow>1 seq>{} src>10.42.1.9/51920 dst>10.43.232.8/5001 size>1024\n"
)
SAMPLE = {
    "nodeName": "edge-1",
    "observedAt": "2026-08-24T12:00:30Z",
    "cpuBusyJiffies": 1,
    "cpuTotalJiffies": 2,
    "memoryTotalBytes": 3,
    "memoryAvailableBytes": 4,
}

JOB_TEMPLATE = {
    "kind": "Job",
    "metadata": {"name": TRAFFIC_JOB, "namespace": NAMESPACE, "generation": 1},
    "spec": {"template": {"spec": {"containers": [{"name": "traffic"}]}}},
}


class World:
    def __init__(self) -> None:
        self.objects = a_cluster_in_good_state(COMMIT, PROBE_IMAGE, UNIT_TOPOLOGY["nodes"])
        self.seen: list[tuple[str, str]] = []
        self.created: dict | None = None
        self.deleted_jobs = 0
        self.partitioned = False
        self.size = 0
        self.interrupt_on = ""
        self.signal_on: tuple[str, ...] = ()
        self.not_ready_after_fault = False
        self.probe_outcomes = (SPOOL / "probe.ndjson").read_text()
        self.received = "".join(RECEIVED.format(i, i) for i in range(10))
        self.nodes_by_address = {address: node for node, address in UNIT_ADDRESSES.items()}
        self.answers = (
            ("get nodes,", lambda _: json.dumps({"items": self.objects + self.job()})),
            ("--dry-run=client", lambda _: json.dumps(JOB_TEMPLATE)),
            (" create -f -", self._create),
            ("delete job", self._delete),
            ("netem-hold", self._partition),
            ("tc qdisc del", self._lift),
            ("jq -n now", lambda _: f"{time.time()}\n1000000\nfq_codel\n1\n1\n"),
            ("date +%s", lambda _: f"{time.time()}\n"),
            ("[ ! -f", lambda _: "0\n"),
            ("wc -c", self._grown),
            ("eth0.window", lambda _: "impaired 1787572801.25\nrestored 1787572831.25\n"),
            ("tail -c", self._samples),
            ("cat /srv/testbed/probe", lambda _: self.probe_outcomes),
            ("cat /srv/testbed/mgen/receiver.log", lambda _: self.received),
            ("cat /srv/testbed/mgen", lambda _: "".join(SENT.format(i, i) for i in range(10))),
        )

    def job(self) -> list[dict]:
        return [self.created] if self.created else []

    def __call__(self, argv: list[str], timeout: int) -> str:
        if argv[0] == "git":
            return self._git(argv)
        node = self.nodes_by_address[argv[-2].split("@")[1]]
        command = argv[-1]
        self.seen.append((node, command))
        if any(text in command for text in self.signal_on):
            signal.raise_signal(signal.SIGINT)
        if self.interrupt_on and self.interrupt_on in command:
            self.interrupt_on = ""
            with contextlib.suppress(CommandFailed):
                self._answer(command)
            raise KeyboardInterrupt
        return self._answer(command)

    def _git(self, argv: list[str]) -> str:
        verb = argv[3]
        if verb == "rev-parse":
            return f"{COMMIT}\n"
        if verb == "branch":
            return "  origin/unit\n"
        return ""

    def _answer(self, command: str) -> str:
        if command == "true" and self.partitioned:
            raise CommandFailed("timed out")
        return next((answer(command) for text, answer in self.answers if text in command), "")

    def _create(self, command: str) -> str:
        self.created = yaml.safe_load(command.split("<<'MANIFEST'\n")[1].rsplit("MANIFEST", 1)[0])
        self.created["status"] = {"active": 1}
        return ""

    def _delete(self, _: str) -> str:
        self.deleted_jobs += 1
        self.created = None
        return ""

    def _partition(self, _: str) -> str:
        self.partitioned = True
        if self.not_ready_after_fault:
            self.objects[0]["status"] = {"conditions": []}
        raise CommandFailed("cut off", exit_code=255)

    def _lift(self, _: str) -> str:
        self.partitioned = False
        return ""

    def _grown(self, _: str) -> str:
        self.size += 1
        return f"{self.size}\n"

    @staticmethod
    def _samples(command: str) -> str:
        return (
            json.dumps(SAMPLE) + "\n" if "metrics" in command else (SPOOL / "convergence.ndjson").read_text()
        )

    def commands(self, text: str) -> list[str]:
        return [command for _, command in self.seen if text in command]


@pytest.fixture
def world(monkeypatch, clock) -> Iterator[World]:
    fake = World()
    monkeypatch.setattr(cluster, "run_command", fake)
    handler = signal.getsignal(signal.SIGINT)
    yield fake
    signal.signal(signal.SIGINT, handler)


@pytest.fixture
def repository(tmp_path: Path, monkeypatch) -> Path:
    addresses = tmp_path / ADDRESSES_FILE
    addresses.parent.mkdir(parents=True)
    addresses.write_text(yaml.safe_dump(UNIT_ADDRESSES))
    (tmp_path / "topology.yaml").write_text(yaml.safe_dump(UNIT_TOPOLOGY))
    versions = yaml.safe_load((ROOT / "versions.yaml").read_text())
    versions["workload_images"] = {"mgen": TAG, "service_probe": TAG}
    (tmp_path / "versions.yaml").write_text(yaml.safe_dump(versions))
    shutil.copy(ROOT / "flux.yaml", tmp_path / "flux.yaml")
    (tmp_path / "stacks/edgemesh").mkdir(parents=True)
    (tmp_path / "experiments").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def an_experiment(repository: Path, content: dict) -> Path:
    path = repository / "experiments" / "unit.yaml"
    path.write_text(yaml.safe_dump(content))
    return path


def the_record(repository: Path) -> dict:
    return json.loads(next((repository / "results").glob("*/run.json")).read_text())


def collected(repository: Path) -> set[str]:
    return {path.name for path in next((repository / "results").iterdir()).iterdir()}


def test_a_partition_run_deploys_measures_collects_reports_and_empties_its_spools(world, repository) -> None:
    directory = run_experiment(repository, an_experiment(repository, PROBE_RUN))

    record = the_record(repository)
    assert record["experiment"]["name"] == "unit"
    assert (record["stack"], record["commit"], record["failure"]) == ("edgemesh", COMMIT, None)
    assert record["finished_at"]
    assert [cycle["repetition"] for cycle in record["cycles"]] == [1, 2]
    assert record["placement"]["echo-a"]["node"] == "edge-2"
    assert {"report.md", "edge-1.probe.ndjson", "edge-2.metrics.ndjson"} <= collected(repository)
    assert "Experiment `unit`, stack `edgemesh`" in (directory / "report.md").read_text()
    assert world.created is None
    assert world.deleted_jobs == 1
    assert not world.partitioned
    assert world.commands("rm -f /srv/testbed/probe/")
    assert "commit: abc123def" in world.commands(" apply -f -")[0]


def test_an_mgen_run_sends_to_the_service_and_copies_both_ends(world, repository) -> None:
    run_experiment(repository, an_experiment(repository, MGEN_RUN))

    assert {"edge-1.sender.log", "edge-2.receiver.log"} <= collected(repository)
    assert world.commands(": > /srv/testbed/mgen/receiver.log")
    created = next(
        command for command in world.commands(" create -f -") if "mgen-receiver.testbed-system.svc" in command
    )
    assert "/srv/testbed/mgen/unit-" in created


def test_an_idle_run_starts_no_job_and_cannot_be_refused_for_a_silent_traffic_file(world, repository) -> None:
    run_experiment(repository, an_experiment(repository, IDLE_RUN))

    assert the_record(repository)["failure"] is None
    assert not world.commands("create job")
    assert not world.commands("delete job")


def test_pressing_ctrl_c_during_a_partition_leaves_no_job_and_no_qdisc_and_keeps_what_was_measured(
    world, repository
) -> None:
    world.interrupt_on = "netem-hold"

    with pytest.raises(RunError, match="interrupted"):
        run_experiment(repository, an_experiment(repository, PROBE_RUN))

    assert the_record(repository)["failure"] == "interrupted"
    assert the_record(repository)["finished_at"]
    assert world.created is None
    assert not world.partitioned
    assert "edge-1.probe.ndjson" in collected(repository)
    assert not world.commands("rm -f")


def test_pressing_ctrl_c_while_the_job_is_being_created_still_deletes_it(world, repository) -> None:
    world.interrupt_on = " create -f -"

    with pytest.raises(RunError, match="interrupted"):
        run_experiment(repository, an_experiment(repository, PROBE_RUN))

    assert world.created is None


def test_the_second_signal_uv_sends_for_one_ctrl_c_cannot_stop_the_cleanup(world, repository) -> None:
    world.signal_on = ("netem-hold", "delete job", "cat /srv/testbed/probe")

    try:
        with pytest.raises(RunError, match="interrupted"):
            run_experiment(repository, an_experiment(repository, PROBE_RUN))
    except KeyboardInterrupt:
        pytest.fail("a later SIGINT interrupted the cleanup")

    assert the_record(repository)["finished_at"]
    assert world.created is None
    assert "edge-1.probe.ndjson" in collected(repository)


def test_a_cluster_that_does_not_recover_fails_the_run_and_collects_it(world, repository) -> None:
    world.not_ready_after_fault = True

    with pytest.raises(RunError, match="did not recover in time"):
        run_experiment(repository, an_experiment(repository, PROBE_RUN))

    record = the_record(repository)
    assert "is not Ready" in record["failure"]
    assert len(record["cycles"]) == 1
    assert world.created is None
    assert "edge-1.probe.ndjson" in collected(repository)
    assert not world.commands("rm -f")


def test_a_job_left_behind_is_refused_before_a_run_starts_and_is_not_deleted(world, repository) -> None:
    world.objects.append(an_object("Job", TRAFFIC_JOB, NAMESPACE))

    with pytest.raises(RunError, match="holds the lock"):
        run_experiment(repository, an_experiment(repository, PROBE_RUN))

    assert not world.commands("delete job")
    assert not (repository / "results").exists()


def test_a_deployment_that_never_settles_names_what_is_missing(world, repository) -> None:
    world.objects[0]["status"] = {"conditions": []}

    with pytest.raises(RunError, match="did not settle"):
        run_experiment(repository, an_experiment(repository, PROBE_RUN))


@pytest.mark.parametrize(
    ("spoil", "message"),
    [
        (lambda w: setattr(w, "probe_outcomes", ""), "probe.ndjson is missing or empty"),
        (
            lambda w: setattr(
                w,
                "probe_outcomes",
                (SPOOL / "probe.ndjson").read_text().replace('"outcome":"success"', '"outcome":"timeout"'),
            ),
            "no probe attempt succeeded",
        ),
    ],
)
def test_a_run_whose_files_show_nothing_worked_fails_and_keeps_its_spools(
    world, repository, spoil, message: str
) -> None:
    spoil(world)

    with pytest.raises(RunError, match=message):
        run_experiment(repository, an_experiment(repository, PROBE_RUN))

    assert not world.commands("rm -f")


def test_an_mgen_run_with_no_packet_received_fails(world, repository) -> None:
    world.received = "12:00:00.000000 START Mgen Version 5.1.1\n"

    with pytest.raises(RunError, match="no packet reached the receiver"):
        run_experiment(repository, an_experiment(repository, MGEN_RUN))


def a_job(host_network: bool = False) -> dict:
    return {
        "spec": {"template": {"spec": {"hostNetwork": host_network, "containers": [{"name": "traffic"}]}}}
    }


def test_the_probe_job_is_told_its_run_and_the_deadline_outlasts_the_longest_run() -> None:
    experiment = Experiment.model_validate(PROBE_RUN)
    job = traffic_job(a_job(), experiment, "unit-1", "10.0.0.3")

    assert job["spec"]["template"]["spec"]["containers"][0]["args"] == ["unit-1"]
    longest = 10 + GUARD_TIMEOUT + 2 * (35 + GUARD_TIMEOUT)
    assert job["spec"]["activeDeadlineSeconds"] == job_seconds(experiment) > longest


@pytest.mark.parametrize(
    ("host_network", "target"),
    [(False, "mgen-receiver.testbed-system.svc.cluster.local"), (True, "10.0.0.3")],
)
def test_the_mgen_job_targets_the_address_its_network_can_reach(host_network: bool, target: str) -> None:
    job = traffic_job(a_job(host_network), Experiment.model_validate(MGEN_RUN), "unit-1", "10.0.0.3")

    assert job["spec"]["template"]["spec"]["containers"][0]["args"] == [
        "instance",
        "sender",
        "event",
        f"0.0 ON 1 UDP DST {target}/5001 PERIODIC [100 1024]",
        "output",
        "/srv/testbed/mgen/unit-1.log",
        "flush",
        "txlog",
    ]


def git_answers(status: str = "", diff_exit: int | None = None):
    def answer(argv: list[str], timeout: int) -> str:
        if argv[3] == "status":
            return status
        if diff_exit is not None:
            raise CommandFailed("git diff", exit_code=diff_exit)
        return ""

    return answer


@pytest.mark.parametrize(
    ("answers", "tag", "message"),
    [
        (git_answers(status=" M versions.yaml\n"), TAG, "not clean"),
        (git_answers(), "0.11.2", "does not name the commit"),
        (git_answers(diff_exit=1), TAG, "changed since"),
        (git_answers(diff_exit=128), TAG, "cannot compare"),
    ],
)
def test_a_tree_or_pin_a_run_could_not_record_truthfully_is_refused(
    monkeypatch, answers, tag: str, message: str
) -> None:
    monkeypatch.setattr(cluster, "run_command", answers)

    failures = repository_failures(Path(), {"workload_images": {"mgen": tag, "service_probe": tag}})

    assert any(message in failure for failure in failures)


def test_a_clean_tree_with_matching_pins_is_accepted(monkeypatch) -> None:
    monkeypatch.setattr(cluster, "run_command", git_answers())

    assert repository_failures(Path(), {"workload_images": {"mgen": TAG, "service_probe": TAG}}) == []


CHURN = PodChurn(
    kind="pod-churn", node="edge-2", pods="mgen-receiver", ready_timeout_seconds=30, recover_seconds=5
)
OLD_POD = ("uid-old", "mgen-receiver-old", True)
NEW_POD = ("uid-new", "mgen-receiver-new", True)
PENDING_POD = ("uid-new", "mgen-receiver-new", False)
TERMINATING = ("uid-old", "mgen-receiver-old", False)


class Pods:
    def __init__(self, listings: list[list[tuple]]) -> None:
        self.listings = listings
        self.deletions: list[str] = []

    def __call__(self, command: str) -> str:
        if "delete pod" in command:
            self.deletions.append(command.split("delete pod ")[1])
            return ""
        pods = self.listings.pop(0) if len(self.listings) > 1 else self.listings[0]
        return json.dumps(
            {
                "items": [
                    {
                        "metadata": {"uid": uid, "name": name},
                        "status": {"conditions": [{"type": "Ready", "status": str(ready)}]},
                    }
                    for uid, name, ready in pods
                ]
            }
        )


def test_a_churn_recovery_is_stamped_when_the_new_pod_is_ready_not_when_it_was_deleted(
    shell, clock, unit_cluster
) -> None:
    pods = Pods([[OLD_POD], [TERMINATING], [TERMINATING, PENDING_POD], [PENDING_POD], [NEW_POD]])
    shell(pods)

    began_at, ended_at = _churn(unit_cluster, CHURN)

    assert pods.deletions == ["mgen-receiver-old --wait=false"]
    assert (ended_at - began_at).total_seconds() == 8.0


@pytest.mark.parametrize(
    ("listing", "message"),
    [([TERMINATING], "0 ready"), ([PENDING_POD], "0 ready"), ([OLD_POD, NEW_POD], "2 ready")],
)
def test_churn_refuses_unless_exactly_one_ready_pod_is_on_the_node(
    shell, clock, unit_cluster, listing: list, message: str
) -> None:
    pods = Pods([listing])
    shell(pods)

    with pytest.raises(RunError, match=message):
        _churn(unit_cluster, CHURN)

    assert pods.deletions == []


@pytest.mark.parametrize("listings", [[[OLD_POD], [PENDING_POD]], [[OLD_POD]]])
def test_a_pod_that_never_comes_back_or_the_old_pod_ready_again_fails_the_cycle(
    shell, clock, unit_cluster, listings: list
) -> None:
    shell(Pods(listings))

    with pytest.raises(RunError, match="within 30s"):
        _churn(unit_cluster, CHURN)


def test_run_without_a_path_lists_the_experiments(repository, capsys) -> None:
    an_experiment(repository, IDLE_RUN)

    assert main(["run"]) == 0
    assert capsys.readouterr().out.strip() == "experiments/unit.yaml"


def test_analyse_writes_a_report_next_to_the_raw_files(world, repository, capsys) -> None:
    directory = run_experiment(repository, an_experiment(repository, IDLE_RUN))
    (directory / "report.md").unlink()

    assert main(["analyse", str(directory)]) == 0
    assert (directory / "report.md").read_text()
    assert main(["analyse"]) == 1
    assert "results directory" in capsys.readouterr().err
