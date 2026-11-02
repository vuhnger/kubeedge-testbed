from __future__ import annotations

import json
import shlex
import signal
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import cluster as nodes
from .cluster import (
    SPOOL_DIRECTORY,
    Cluster,
    CommandFailed,
    RunError,
    deploy,
    load_cluster,
    netem_apply,
    netem_clear,
    netem_window,
    pinned_images,
    pods_on,
    pushed_head,
    read_objects,
    read_snapshot,
)
from .config import Experiment, PodChurn, read_experiment, read_versions
from .metrics import analyse
from .preflight import (
    TRAFFIC_JOB,
    WORKLOADS_NAMESPACE,
    Expected,
    Snapshot,
    deployment_failures,
    guard_failures,
    preflight_failures,
    stalled_files,
)
from .report import as_markdown
from .results import ResultsError, read_run

TEMPLATES = {"probe": "service-probe", "mgen": "mgen-sender"}
IMAGE_SOURCES = {"mgen": "workloads/mgen", "service_probe": "workloads/service-probe"}
RECEIVER_SERVICE = f"mgen-receiver.{WORKLOADS_NAMESPACE}.svc.cluster.local"
MGEN_FLOW = "0.0 ON 1 UDP DST {target}/5001 PERIODIC [100 1024]"
MGEN_DIRECTORY = f"{SPOOL_DIRECTORY}/mgen"
PROBE_DIRECTORY = f"{SPOOL_DIRECTORY}/probe"
RECEIVER_LOG = f"{MGEN_DIRECTORY}/receiver.log"
METRICS_SPOOL = f"{SPOOL_DIRECTORY}/metrics.ndjson"
CONVERGENCE_SPOOL = f"{SPOOL_DIRECTORY}/convergence.ndjson"

GIT_TIMEOUT = 30
GIT_DIFF_FOUND_CHANGES = 1
SETTLE_TIMEOUT = 300
SETTLE_INTERVAL = 5
GUARD_TIMEOUT = 120
GUARD_INTERVAL = 2
CHURN_INTERVAL = 2
JOB_DEADLINE_MARGIN = 120
STOP_TIMEOUT = 60
UNREADABLE_RUN = (ResultsError, KeyError, ValueError, TypeError, IndexError)


def repository_failures(root: Path, versions: dict) -> list[str]:
    git = ["git", "-C", str(root)]
    failures = []
    if nodes.run_command([*git, "status", "--porcelain"], GIT_TIMEOUT).strip():
        failures.append("the tree is not clean, so the run would not deploy what it records")
    for image, source in IMAGE_SOURCES.items():
        tag = versions["workload_images"][image]
        commit = tag.removeprefix("sha-")
        if commit == tag:
            failures.append(f"{image} pins '{tag}', which does not name the commit it was built from")
            continue
        try:
            nodes.run_command([*git, "diff", "--quiet", commit, "HEAD", "--", source], GIT_TIMEOUT)
        except CommandFailed as error:
            if error.exit_code == GIT_DIFF_FOUND_CHANGES:
                failures.append(f"{source} changed since {tag}, so the image is not what this commit says")
            else:
                failures.append(f"cannot compare {source} with {tag}: {error}")
    return failures


def job_seconds(experiment: Experiment) -> int:
    per_repetition = experiment.fault.longest_seconds + GUARD_TIMEOUT if experiment.fault else 0
    return (
        experiment.baseline_seconds
        + GUARD_TIMEOUT
        + experiment.repetitions * per_repetition
        + JOB_DEADLINE_MARGIN
    )


def traffic_job(job: dict, experiment: Experiment, run_id: str, receiver_address: str) -> dict:
    job["spec"]["activeDeadlineSeconds"] = job_seconds(experiment)
    pod = job["spec"]["template"]["spec"]
    if experiment.traffic == "probe":
        arguments = [run_id]
    else:
        target = receiver_address if pod.get("hostNetwork") else RECEIVER_SERVICE
        arguments = [
            "instance",
            "sender",
            "event",
            MGEN_FLOW.format(target=target),
            "output",
            f"{MGEN_DIRECTORY}/{run_id}.log",
            "flush",
            "txlog",
        ]
    pod["containers"][0]["args"] = arguments
    return job


def traffic_files(cluster: Cluster, experiment: Experiment, run_id: str) -> list[tuple[str, str, str]]:
    if experiment.traffic == "none":
        return []
    sender = cluster.traffic_node("sender")
    if experiment.traffic == "probe":
        return [(sender, f"{PROBE_DIRECTORY}/{run_id}.ndjson", f"{sender}.probe.ndjson")]
    receiver = cluster.traffic_node("receiver")
    return [
        (sender, f"{MGEN_DIRECTORY}/{run_id}.log", f"{sender}.sender.log"),
        (receiver, RECEIVER_LOG, f"{receiver}.receiver.log"),
    ]


def _wait_for_deployment(cluster: Cluster, expected: Expected) -> None:
    deadline = time.monotonic() + SETTLE_TIMEOUT
    failures: list[str] = []
    while time.monotonic() < deadline:
        failures = deployment_failures(read_objects(cluster), expected)
        if not failures:
            return
        time.sleep(SETTLE_INTERVAL)
    raise RunError("the deployment did not settle:\n  " + "\n  ".join(failures))


def _placement(snapshot: Snapshot) -> dict[str, dict]:
    return {
        pod["metadata"]["name"]: {
            "node": pod["spec"].get("nodeName"),
            "images": [
                status.get("imageID") for status in (pod.get("status") or {}).get("containerStatuses") or ()
            ],
        }
        for pod in snapshot.of("Pod", WORKLOADS_NAMESPACE)
    }


def _write(directory: Path, record: dict) -> None:
    text = json.dumps(record, indent=2, sort_keys=True, default=str) + "\n"
    (directory / "run.json").write_text(text)


def _guard(
    cluster: Cluster, experiment: Experiment, expected: Expected, files: list[tuple[str, str, str]]
) -> None:
    fault = experiment.fault
    target_pods = fault.pods if isinstance(fault, PodChurn) else "echo"
    deadline = time.monotonic() + GUARD_TIMEOUT
    sizes: dict[tuple[str, str], int] = {}
    while True:
        try:
            latest = {(node, path): nodes.file_size(cluster, node, path) for node, path, _ in files}
            snapshot = read_objects(cluster)
        except CommandFailed as error:
            failures = [str(error)]
        else:
            failures = guard_failures(snapshot, expected, target_pods, bool(files))
            failures += stalled_files(sizes, latest)
            if not sizes and files:
                failures.append("the first sample of the file sizes has nothing to compare with")
            sizes = latest
        if not failures:
            return
        if time.monotonic() >= deadline:
            raise RunError("the cluster did not recover in time:\n  " + "\n  ".join(failures))
        time.sleep(GUARD_INTERVAL)


def _partition(cluster: Cluster, node: str, hold_seconds: int) -> tuple[datetime, datetime]:
    began_at = nodes.now()
    netem_apply(cluster, node, hold_seconds)
    remaining = began_at + timedelta(seconds=hold_seconds) - nodes.now()
    time.sleep(max(0.0, remaining.total_seconds()))
    netem_clear(cluster, node)
    return netem_window(cluster, node)


def _churn(cluster: Cluster, fault: PodChurn) -> tuple[datetime, datetime]:
    ready = [(uid, name) for uid, name, is_ready in pods_on(cluster, fault.node, fault.pods) if is_ready]
    if len(ready) != 1:
        raise RunError(
            f"{len(ready)} ready {fault.pods} pods on {fault.node}, and churn needs exactly one "
            "so the outage it measures belongs to a single replacement"
        )
    uid, name = ready[0]
    began_at = nodes.now()
    cluster.kubectl(f"-n {WORKLOADS_NAMESPACE} delete pod {name} --wait=false")
    give_up_at = began_at + timedelta(seconds=fault.ready_timeout_seconds)
    while nodes.now() < give_up_at:
        time.sleep(CHURN_INTERVAL)
        if any(is_ready and other != uid for other, _, is_ready in pods_on(cluster, fault.node, fault.pods)):
            return began_at, nodes.now()
    raise RunError(f"no pod replaced {name} on {fault.node} within {fault.ready_timeout_seconds}s")


def _start_traffic(cluster: Cluster, experiment: Experiment, run_id: str) -> None:
    template = TEMPLATES[experiment.traffic]
    job = json.loads(
        cluster.kubectl(
            f"-n {WORKLOADS_NAMESPACE} create job {TRAFFIC_JOB} --from=cronjob/{template} "
            "--dry-run=client -o json"
        )
    )
    receiver = cluster.addresses[cluster.traffic_node("receiver")]
    cluster.send_manifest("create", [traffic_job(job, experiment, run_id, receiver)])


def _measure(
    cluster: Cluster,
    experiment: Experiment,
    expected: Expected,
    files: list[tuple[str, str, str]],
    record: dict,
) -> None:
    fault = experiment.fault
    if files:
        _guard(cluster, experiment, expected, files)
    time.sleep(experiment.baseline_seconds)
    if not fault:
        return
    for repetition in range(1, experiment.repetitions + 1):
        _guard(cluster, experiment, expected, files)
        print(f"repetition {repetition} of {experiment.repetitions}", flush=True)
        if isinstance(fault, PodChurn):
            began_at, ended_at = _churn(cluster, fault)
        else:
            began_at, ended_at = _partition(cluster, fault.node, fault.hold_seconds)
        record["cycles"].append(
            {
                "repetition": repetition,
                "kind": fault.kind,
                "target_node": fault.node,
                "impaired_at": began_at,
                "recovered_at": ended_at,
            }
        )
        time.sleep(fault.recover_seconds)


def _stop(cluster: Cluster, experiment: Experiment, job_created: bool) -> list[str]:
    problems = []
    if job_created:
        try:
            cluster.kubectl(
                f"-n {WORKLOADS_NAMESPACE} delete job {TRAFFIC_JOB} --ignore-not-found "
                f"--cascade=foreground --timeout={STOP_TIMEOUT}s",
                STOP_TIMEOUT + 10,
            )
        except CommandFailed as error:
            problems.append(f"could not delete the traffic Job: {error}")
    if experiment.fault and not isinstance(experiment.fault, PodChurn):
        try:
            netem_clear(cluster, experiment.fault.node)
        except CommandFailed as error:
            problems.append(f"could not restore {experiment.fault.node}: {error}")
    return problems


def _collect(
    cluster: Cluster,
    files: list[tuple[str, str, str]],
    marks: dict[str, dict[str, int]],
    directory: Path,
) -> list[str]:
    problems = []
    for node, path, name in files:
        try:
            copied = cluster.ssh(node, f"cat {shlex.quote(path)}", nodes.LOG_COPY_TIMEOUT)
        except CommandFailed as error:
            problems.append(f"could not copy {path}: {error}")
        else:
            (directory / name).write_text(copied)
    for spool, by_node in marks.items():
        for node, marked in by_node.items():
            try:
                samples = nodes.spool_samples(cluster, node, spool, marked)
            except CommandFailed as error:
                problems.append(f"could not copy {spool}: {error}")
            else:
                (directory / f"{node}.{Path(spool).stem}.ndjson").write_text(samples)
    return problems


def write_report(directory: Path) -> Path:
    path = directory / "report.md"
    path.write_text(as_markdown(analyse(read_run(directory))))
    return path


def check_run(
    directory: Path, experiment: Experiment, cluster: Cluster, files: list[tuple[str, str, str]]
) -> list[str]:
    expected = [name for _, _, name in files] + [
        f"{node}.{Path(spool).stem}.ndjson"
        for node in cluster.edge_nodes
        for spool in (METRICS_SPOOL, CONVERGENCE_SPOOL)
    ]
    problems = [
        f"{name} is missing or empty"
        for name in expected
        if not (directory / name).exists() or not (directory / name).stat().st_size
    ]
    try:
        observations = read_run(directory)
        write_report(directory)
    except UNREADABLE_RUN as error:
        return [*problems, f"the raw files do not make a report: {error!r}"]
    if experiment.traffic == "probe" and not any(
        attempt.outcome == "success" for attempt in observations.attempts
    ):
        problems.append("no probe attempt succeeded, so the run measured a path that never worked")
    if experiment.traffic == "mgen" and not observations.received:
        problems.append("no packet reached the receiver, so the run measured a path that never worked")
    return problems


def _empty_spools(cluster: Cluster, files: list[tuple[str, str, str]]) -> None:
    for node, path, _ in files:
        command = f": > {RECEIVER_LOG}" if path == RECEIVER_LOG else f"rm -f {shlex.quote(path)}"
        cluster.ssh(node, command)


def _deploy_and_check(
    cluster: Cluster, root: Path, experiment: Experiment, commit: str
) -> tuple[Expected, Snapshot]:
    versions = read_versions(root)
    failures = repository_failures(root, versions)
    if failures:
        raise RunError("refusing to deploy:\n  " + "\n  ".join(failures))
    print(f"deploying {experiment.stack} at {commit}", flush=True)
    deploy(cluster, root, versions, experiment.stack, commit)
    expected = Expected(
        commit=commit,
        stack=experiment.stack,
        images=frozenset(f"{image}:{tag}" for image, tag in pinned_images(versions).items()),
        nodes=frozenset(cluster.topology["nodes"]),
        fault_node=experiment.fault.node if experiment.fault else None,
    )
    _wait_for_deployment(cluster, expected)
    snapshot = read_snapshot(cluster)
    failures = preflight_failures(snapshot, expected)
    if failures:
        raise RunError("preflight failed:\n  " + "\n  ".join(failures))
    return expected, snapshot


def _a_record(run_id: str, name: str, experiment: Experiment, commit: str, cluster: Cluster) -> dict:
    return {
        "run_id": run_id,
        "experiment": {"name": name, **experiment.model_dump()},
        "stack": experiment.stack,
        "commit": commit,
        "topology": cluster.topology,
        "started_at": nodes.now(),
        "finished_at": None,
        "cycles": [],
        "failure": None,
    }


def _interrupt_once(_number, _frame) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    raise KeyboardInterrupt


def run_experiment(root: Path, path: Path) -> Path:
    cluster = load_cluster(root)
    experiment = read_experiment(path, cluster.topology)
    commit = pushed_head(root)
    expected, snapshot = _deploy_and_check(cluster, root, experiment, commit)

    run_id = f"{path.stem}-{nodes.now().strftime('%Y%m%dT%H%M%SZ')}"
    directory = root / "results" / run_id
    directory.mkdir(parents=True)
    files = traffic_files(cluster, experiment, run_id)
    record = _a_record(run_id, path.stem, experiment, commit, cluster)
    record["versions"] = read_versions(root)
    record["placement"] = _placement(snapshot)
    record["clock_offsets"] = {node: host.clock_offset for node, host in snapshot.hosts.items()}
    _write(directory, record)
    print(f"running {run_id}", flush=True)

    marks = {
        spool: nodes.spool_mark(cluster, cluster.edge_nodes, spool)
        for spool in (METRICS_SPOOL, CONVERGENCE_SPOOL)
    }
    for node, spooled, _ in files:
        if spooled == RECEIVER_LOG:
            cluster.ssh(node, f": > {RECEIVER_LOG}")

    failure = ""
    job_created = False
    problems: list[str] = []
    signal.signal(signal.SIGINT, _interrupt_once)
    try:
        if experiment.traffic != "none":
            _start_traffic(cluster, experiment, run_id)
            job_created = True
        _measure(cluster, experiment, expected, files, record)
    except KeyboardInterrupt:
        print("interrupted: stopping the traffic and collecting what was measured", flush=True)
        failure = "interrupted"
        job_created = experiment.traffic != "none"
    except RunError as error:
        failure = str(error)
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        problems += _stop(cluster, experiment, job_created)

    problems += _collect(cluster, files, marks, directory)
    record["finished_at"] = nodes.now()
    record["failure"] = "\n".join(filter(None, [failure, *problems])) or None
    _write(directory, record)
    problems += check_run(directory, experiment, cluster, files)
    summary = "\n".join(filter(None, [failure, *problems]))
    if summary:
        record["failure"] = summary
        _write(directory, record)
        raise RunError(f"{run_id} failed, and what it collected is in {directory}:\n{summary}")
    _empty_spools(cluster, files)
    return directory
