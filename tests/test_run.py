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
from conftest import ADDRESSES, NODES, TOPOLOGY, WORKLOADS, a_cluster_in_good_state, an_object
from testbed import cluster
from testbed.__main__ import main
from testbed.cluster import RunError, repository_failures
from testbed.config import ADDRESSES_FILE, Experiment, PodChurn
from testbed.run import GUARD_TIMEOUT, _churn, job_seconds, run_experiment, traffic_job

ROOT = Path(__file__).resolve().parents[1]
SPOOL = ROOT / "workloads" / "service-probe" / "testdata" / "spool"
COMMIT = "abc123def"
TAG = "sha-0123abc"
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
LOG = "12:00:{0:02d}.000000 {1} proto>UDP flow>1 seq>{0} dst>10.43.232.8/5001 size>1024\n"
SAMPLE = {
    "nodeName": "edge-1",
    "observedAt": "2026-08-24T12:00:30Z",
    "cpuBusyJiffies": 1,
    "cpuTotalJiffies": 2,
}
SAMPLE |= {"memoryTotalBytes": 3, "memoryAvailableBytes": 4}
CHURN = PodChurn(
    kind="pod-churn", node="edge-2", pods="mgen-receiver", ready_timeout_seconds=30, recover_seconds=5
)
OLD, NEW = ("uid-old", "mgen-receiver-old", True), ("uid-new", "mgen-receiver-new", True)
PENDING, TERMINATING = ("uid-new", "mgen-receiver-new", False), ("uid-old", "mgen-receiver-old", False)
NOT_READY = {"conditions": []}


class World:
    def __init__(self) -> None:
        self.objects = a_cluster_in_good_state(COMMIT, f"ghcr.io/vuhnger/service-probe:{TAG}", NODES)
        self.seen: list[str] = []
        self.job: dict | None = None
        self.deleted_jobs = 0
        self.cut = False
        self.size = 0
        self.interrupt_on = ""
        self.signal_on: tuple[str, ...] = ()
        self.not_ready_after_fault = False
        self.listings: list[list[tuple]] = []
        self.probe = (SPOOL / "probe.ndjson").read_text()
        self.received = "".join(LOG.format(i, "RECV") for i in range(10))
        spec = {"template": {"spec": {"containers": [{"name": "traffic"}]}}}
        template = {"kind": "Job", "metadata": {"name": "traffic", "namespace": WORKLOADS}, "spec": spec}
        convergence = (SPOOL / "convergence.ndjson").read_text()
        self.answers = (
            ("get nodes,", self._everything),
            ("get pods", self._pods),
            ("--dry-run=client", lambda _: json.dumps(template)),
            (" create -f -", self._create),
            ("delete job", self._delete),
            ("netem-hold", self._cut),
            ("tc qdisc del", self._lift),
            ("jq -n now", lambda _: f"{time.time()}\n1000000\nfq_codel\n1\n1\n"),
            ("date +%s", lambda _: f"{time.time()}\n"),
            ("[ ! -f", lambda _: "0\n"),
            ("wc -c", self._grown),
            ("eth0.window", lambda _: "impaired 1787572801.25\nrestored 1787572831.25\n"),
            ("tail -c", lambda c: json.dumps(SAMPLE) + "\n" if "metrics" in c else convergence),
            ("cat /srv/testbed/probe", lambda _: self.probe),
            ("cat /srv/testbed/mgen/receiver.log", lambda _: self.received),
            ("cat /srv/testbed/mgen", lambda _: "".join(LOG.format(i, "SEND") for i in range(10))),
        )

    def __call__(self, argv: list[str], timeout: int) -> str:
        if argv[0] == "git":
            return (
                f"{COMMIT}\n" if argv[3] == "rev-parse" else "  origin/unit\n" if argv[3] == "branch" else ""
            )
        command = argv[-1]
        self.seen.append(command)
        if any(text in command for text in self.signal_on):
            signal.raise_signal(signal.SIGINT)
        if self.interrupt_on and self.interrupt_on in command:
            self.interrupt_on = ""
            with contextlib.suppress(RunError):
                self._answer(command)
            raise KeyboardInterrupt
        return self._answer(command)

    def _answer(self, command: str) -> str:
        if command == "true" and self.cut:
            raise RunError("timed out")
        return next((answer(command) for text, answer in self.answers if text in command), "")

    def _everything(self, _: str) -> str:
        return json.dumps({"items": self.objects + ([self.job] if self.job else [])})

    def _pods(self, command: str) -> str:
        pods = self.listings.pop(0) if len(self.listings) > 1 else self.listings[0]
        items = [
            {
                "metadata": {"uid": uid, "name": name},
                "status": {"conditions": [{"type": "Ready", "status": str(ok)}]},
            }
            for uid, name, ok in pods
        ]
        return json.dumps({"items": items})

    def _create(self, command: str) -> str:
        self.job = yaml.safe_load(command.split("<<'MANIFEST'\n")[1].rsplit("MANIFEST", 1)[0])
        self.job["status"] = {"active": 1}
        return ""

    def _delete(self, _: str) -> str:
        self.deleted_jobs += 1
        self.job = None
        return ""

    def _cut(self, _: str) -> str:
        self.cut = True
        if self.not_ready_after_fault:
            self.objects[0]["status"] = NOT_READY
        raise RunError("cut off", 255)

    def _lift(self, _: str) -> str:
        self.cut = False
        return ""

    def _grown(self, _: str) -> str:
        self.size += 1
        return f"{self.size}\n"

    def commands(self, text: str) -> list[str]:
        return [command for command in self.seen if text in command]


@pytest.fixture
def world(monkeypatch, clock) -> Iterator[World]:
    fake = World()
    monkeypatch.setattr(cluster, "run_command", fake)
    handler = signal.getsignal(signal.SIGINT)
    yield fake
    signal.signal(signal.SIGINT, handler)


@pytest.fixture
def repository(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / ADDRESSES_FILE).parent.mkdir(parents=True)
    (tmp_path / ADDRESSES_FILE).write_text(yaml.safe_dump(ADDRESSES))
    (tmp_path / "topology.yaml").write_text(yaml.safe_dump(TOPOLOGY))
    versions = yaml.safe_load((ROOT / "versions.yaml").read_text())
    versions["workload_images"] = {"mgen": TAG, "service_probe": TAG}
    (tmp_path / "versions.yaml").write_text(yaml.safe_dump(versions))
    shutil.copy(ROOT / "flux.yaml", tmp_path / "flux.yaml")
    (tmp_path / "stacks/edgemesh").mkdir(parents=True)
    (tmp_path / "experiments").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def start(repository: Path, content: dict) -> Path:
    path = repository / "experiments" / "unit.yaml"
    path.write_text(yaml.safe_dump(content))
    return run_experiment(repository, path)


def the_record(repository: Path) -> dict:
    return json.loads(next((repository / "results").glob("*/run.json")).read_text())


def collected(repository: Path) -> set[str]:
    return {path.name for path in next((repository / "results").iterdir()).iterdir()}


@pytest.mark.parametrize(
    ("run", "expect"),
    [
        (PROBE_RUN, ({"edge-1.probe.ndjson", "edge-2.metrics.ndjson"}, [1, 2], "rm -f /srv/testbed/probe/")),
        (MGEN_RUN, ({"edge-1.sender.log", "edge-2.receiver.log"}, [1], ": > /srv/testbed/mgen/receiver.log")),
        (IDLE_RUN, ({"edge-1.metrics.ndjson"}, [], None)),
    ],
    ids=["probe", "mgen", "idle"],
)
def test_a_run_deploys_measures_collects_reports_and_empties_its_spools(
    world, repository, run, expect
) -> None:
    files, cycles, emptied = expect
    directory = start(repository, run)

    record = the_record(repository)
    assert (record["experiment"]["name"], record["stack"], record["commit"], record["failure"]) == (
        "unit",
        "edgemesh",
        COMMIT,
        None,
    )
    assert record["finished_at"]
    assert set(record["clock_offsets"]) == set(NODES)
    assert [cycle["repetition"] for cycle in record["cycles"]] == cycles
    assert record["placement"]["echo-a"]["node"] == "edge-2"
    assert {"report.md", *files} <= collected(repository)
    assert "Experiment `unit`, stack `edgemesh`" in (directory / "report.md").read_text()
    assert (world.job, world.cut) == (None, False)
    assert "commit: abc123def" in world.commands(" apply -f -")[0]
    assert bool(world.commands(emptied or "create job")) == (emptied is not None)
    assert world.deleted_jobs == (run is not IDLE_RUN)


@pytest.mark.parametrize("interrupt_on", ["netem-hold", " create -f -"])
def test_pressing_ctrl_c_leaves_no_job_and_no_qdisc_and_keeps_what_was_measured(
    world, repository, interrupt_on: str
) -> None:
    world.interrupt_on = interrupt_on

    with pytest.raises(RunError, match="interrupted"):
        start(repository, PROBE_RUN)

    assert (the_record(repository)["failure"], bool(the_record(repository)["finished_at"])) == (
        "interrupted",
        True,
    )
    assert (world.job, world.cut) == (None, False)
    assert "edge-1.probe.ndjson" in collected(repository)
    assert not world.commands("rm -f")


def test_the_second_signal_uv_sends_for_one_ctrl_c_cannot_stop_the_cleanup(world, repository) -> None:
    world.signal_on = ("netem-hold", "delete job", "cat /srv/testbed/probe")

    try:
        with pytest.raises(RunError, match="interrupted"):
            start(repository, PROBE_RUN)
    except KeyboardInterrupt:
        pytest.fail("a later SIGINT interrupted the cleanup")

    assert the_record(repository)["finished_at"]
    assert world.job is None
    assert "edge-1.probe.ndjson" in collected(repository)


def test_a_cluster_that_does_not_recover_fails_the_run_and_collects_it(world, repository) -> None:
    world.not_ready_after_fault = True

    with pytest.raises(RunError, match="did not recover in time"):
        start(repository, PROBE_RUN)

    record = the_record(repository)
    assert "is not Ready" in record["failure"]
    assert len(record["cycles"]) == 1
    assert world.job is None
    assert "edge-1.probe.ndjson" in collected(repository)
    assert not world.commands("rm -f")


@pytest.mark.parametrize(
    ("spoil", "message"),
    [
        (lambda w: w.objects.append(an_object("Job", "traffic", WORKLOADS)), "holds the lock"),
        (lambda w: w.objects[0].update(status=NOT_READY), "did not settle"),
    ],
)
def test_a_cluster_that_is_not_ready_is_refused_before_any_result_is_written(
    world, repository, spoil, message
) -> None:
    spoil(world)

    with pytest.raises(RunError, match=message):
        start(repository, PROBE_RUN)

    assert not world.commands("delete job")
    assert not (repository / "results").exists()


@pytest.mark.parametrize(
    ("run", "spoil", "message"),
    [
        (PROBE_RUN, lambda w: setattr(w, "probe", ""), "probe.ndjson is missing or empty"),
        (
            PROBE_RUN,
            lambda w: setattr(w, "probe", w.probe.replace('"outcome":"success"', '"outcome":"timeout"')),
            "no probe attempt succeeded",
        ),
        (MGEN_RUN, lambda w: setattr(w, "received", "12:00:00.000000 START Mgen\n"), "no packet reached"),
    ],
)
def test_a_run_whose_files_show_nothing_worked_fails_and_keeps_its_spools(
    world, repository, run, spoil, message
) -> None:
    spoil(world)

    with pytest.raises(RunError, match=message):
        start(repository, run)

    assert not world.commands("rm -f")


@pytest.mark.parametrize(
    ("run", "host_network", "args"),
    [
        (PROBE_RUN, False, ["unit-1"]),
        (MGEN_RUN, False, "mgen-receiver.testbed-system.svc.cluster.local"),
        (MGEN_RUN, True, "10.0.0.3"),
    ],
)
def test_the_job_is_told_its_run_and_the_deadline_outlasts_the_longest_run(run, host_network, args) -> None:
    experiment = Experiment.model_validate(run)
    pod = {"hostNetwork": host_network, "containers": [{"name": "traffic"}]}

    job = traffic_job({"spec": {"template": {"spec": pod}}}, experiment, "unit-1", "10.0.0.3")

    sent = job["spec"]["template"]["spec"]["containers"][0]["args"]
    assert (
        (sent == args)
        if isinstance(args, list)
        else (f"0.0 ON 1 UDP DST {args}/5001 PERIODIC [100 1024]" in sent)
    )
    assert job["spec"]["activeDeadlineSeconds"] == job_seconds(experiment)
    assert job_seconds(experiment) > 10 + GUARD_TIMEOUT + experiment.repetitions * (35 + GUARD_TIMEOUT)


def git_answers(status: str = "", diff_exit: int | None = None):
    def answer(argv: list[str], timeout: int) -> str:
        if argv[3] == "status":
            return status
        if diff_exit is not None:
            raise RunError("git diff", diff_exit)
        return ""

    return answer


@pytest.mark.parametrize(
    ("answers", "tag", "message"),
    [
        (git_answers(status=" M versions.yaml\n"), TAG, "not clean"),
        (git_answers(), "0.11.2", "does not name the commit"),
        (git_answers(diff_exit=1), TAG, "changed since"),
        (git_answers(diff_exit=128), TAG, "cannot compare"),
        (git_answers(), TAG, None),
    ],
)
def test_a_tree_or_pin_a_run_could_not_record_truthfully_is_refused(
    monkeypatch, answers, tag, message
) -> None:
    monkeypatch.setattr(cluster, "run_command", answers)

    failures = repository_failures(Path(), {"workload_images": {"mgen": tag, "service_probe": tag}})

    assert any(message in failure for failure in failures) if message else failures == []


@pytest.mark.parametrize(
    ("listings", "message"),
    [
        ([[OLD], [TERMINATING], [TERMINATING, PENDING], [PENDING], [NEW]], None),
        ([[TERMINATING]], "0 ready"),
        ([[OLD, NEW]], "2 ready"),
        ([[OLD], [PENDING]], "within 30s"),
    ],
)
def test_churn_replaces_exactly_one_ready_pod_and_is_stamped_when_the_new_one_is_ready(
    world, unit_cluster, listings, message
) -> None:
    world.listings = listings

    if message:
        with pytest.raises(RunError, match=message):
            _churn(unit_cluster, CHURN)
        assert bool(world.commands("delete pod")) == (message == "within 30s")
        return
    began_at, ended_at = _churn(unit_cluster, CHURN)

    assert world.commands("delete pod mgen-receiver-old --wait=false")
    assert (ended_at - began_at).total_seconds() == 8.0


def test_run_without_a_path_lists_the_experiments_and_analyse_rebuilds_a_report(
    world, repository, capsys
) -> None:
    directory = start(repository, IDLE_RUN)
    (directory / "report.md").unlink()
    capsys.readouterr()

    assert main(["run"]) == 0
    assert capsys.readouterr().out.strip() == "experiments/unit.yaml"
    assert main(["analyse", str(directory)]) == 0
    assert (directory / "report.md").read_text()
    assert main(["analyse"]) == 1
