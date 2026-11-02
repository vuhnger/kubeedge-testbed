from __future__ import annotations

import json
import shlex
import signal
import time
from datetime import timedelta
from pathlib import Path

from . import cluster as nodes
from .config import Experiment, Partition, PodChurn, read_experiment, read_versions
from .metrics import analyse
from .report import as_markdown
from .results import ResultsError, read_run

TEMPLATES = {"probe": "service-probe", "mgen": "mgen-sender"}
SPOOL = "/srv/testbed"
RECEIVER_SERVICE = f"mgen-receiver.{nodes.WORKLOADS}.svc.cluster.local"
RECEIVER_LOG = f"{SPOOL}/mgen/receiver.log"
NODE_SPOOLS = (f"{SPOOL}/metrics.ndjson", f"{SPOOL}/convergence.ndjson")
GUARD_TIMEOUT = 120
JOB_DEADLINE_MARGIN = 120
UNREADABLE_RUN = (ResultsError, KeyError, ValueError, TypeError, IndexError)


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
    target = receiver_address if pod.get("hostNetwork") else RECEIVER_SERVICE
    flow = f"0.0 ON 1 UDP DST {target}/5001 PERIODIC [100 1024]"
    mgen = ["instance", "sender", "event", flow, "output", f"{SPOOL}/mgen/{run_id}.log", "flush", "txlog"]
    pod["containers"][0]["args"] = [run_id] if experiment.traffic == "probe" else mgen
    return job


def traffic_files(cluster: nodes.Cluster, experiment: Experiment, run_id: str) -> list[tuple[str, str, str]]:
    if experiment.traffic == "none":
        return []
    sender = cluster.traffic_node("sender")
    if experiment.traffic == "probe":
        return [(sender, f"{SPOOL}/probe/{run_id}.ndjson", f"{sender}.probe.ndjson")]
    receiver = cluster.traffic_node("receiver")
    return [
        (sender, f"{SPOOL}/mgen/{run_id}.log", f"{sender}.sender.log"),
        (receiver, RECEIVER_LOG, f"{receiver}.receiver.log"),
    ]


def _refuse(title, failures):
    if failures:
        raise nodes.RunError(f"{title}:\n  " + "\n  ".join(failures))


def _deploy_and_check(cluster, root, experiment, commit):
    versions = read_versions(root)
    _refuse("refusing to deploy", nodes.repository_failures(root, versions))
    print(f"deploying {experiment.stack} at {commit}", flush=True)
    nodes.deploy(cluster, root, versions, experiment.stack, commit)
    expected = nodes.Expected(
        commit=commit,
        stack=experiment.stack,
        images=frozenset(f"{image}:{tag}" for image, tag in nodes.pinned_images(versions).items()),
        nodes=frozenset(cluster.topology["nodes"]),
        fault_node=experiment.fault.node if experiment.fault else None,
    )
    deadline = time.monotonic() + 300
    while failures := nodes.deployment_failures(nodes.read_objects(cluster), expected):
        if time.monotonic() >= deadline:
            _refuse("the deployment did not settle", failures)
        time.sleep(5)
    snapshot = nodes.read_snapshot(cluster)
    _refuse("preflight failed", nodes.preflight_failures(snapshot, expected))
    return expected, snapshot


def _guard(cluster, experiment, expected, files):
    fault = experiment.fault
    target_pods = fault.pods if isinstance(fault, PodChurn) else "echo"
    deadline = time.monotonic() + GUARD_TIMEOUT
    sizes: dict[tuple[str, str], int] = {}
    while True:
        try:
            latest = {(node, path): nodes.file_size(cluster, node, path) for node, path, _ in files}
            failures = nodes.guard_failures(nodes.read_objects(cluster), expected, target_pods, bool(files))
            failures += nodes.stalled_files(sizes, latest)
            if files and not sizes:
                failures.append("the first sample of the file sizes has nothing to compare with")
            sizes = latest
        except nodes.RunError as error:
            failures = [str(error)]
        if not failures:
            return
        if time.monotonic() >= deadline:
            _refuse("the cluster did not recover in time", failures)
        time.sleep(2)


def _partition(cluster, fault):
    began_at = nodes.now()
    nodes.netem_apply(cluster, fault.node, fault.hold_seconds)
    remaining = began_at + timedelta(seconds=fault.hold_seconds) - nodes.now()
    time.sleep(max(0.0, remaining.total_seconds()))
    nodes.netem_clear(cluster, fault.node)
    return nodes.netem_window(cluster, fault.node)


def _churn(cluster, fault):
    ready = [
        (uid, name) for uid, name, is_ready in nodes.pods_on(cluster, fault.node, fault.pods) if is_ready
    ]
    if len(ready) != 1:
        raise nodes.RunError(
            f"{len(ready)} ready {fault.pods} pods on {fault.node}, and churn needs exactly one"
        )
    uid, name = ready[0]
    began_at = nodes.now()
    cluster.kubectl(f"-n {nodes.WORKLOADS} delete pod {name} --wait=false")
    give_up_at = began_at + timedelta(seconds=fault.ready_timeout_seconds)
    while nodes.now() < give_up_at:
        time.sleep(2)
        if any(ok and other != uid for other, _, ok in nodes.pods_on(cluster, fault.node, fault.pods)):
            return began_at, nodes.now()
    raise nodes.RunError(f"no pod replaced {name} on {fault.node} within {fault.ready_timeout_seconds}s")


def _start_traffic(cluster, experiment, run_id):
    create = (
        f"-n {nodes.WORKLOADS} create job {nodes.TRAFFIC_JOB} --from=cronjob/{TEMPLATES[experiment.traffic]}"
    )
    job = json.loads(cluster.kubectl(f"{create} --dry-run=client -o json"))
    receiver = cluster.addresses[cluster.traffic_node("receiver")]
    cluster.send_manifest("create", [traffic_job(job, experiment, run_id, receiver)])


def _measure(cluster, experiment, expected, files, record):
    fault = experiment.fault
    if files:
        _guard(cluster, experiment, expected, files)
    time.sleep(experiment.baseline_seconds)
    if not fault:
        return
    for repetition in range(1, experiment.repetitions + 1):
        _guard(cluster, experiment, expected, files)
        print(f"repetition {repetition} of {experiment.repetitions}", flush=True)
        began_at, ended_at = (
            _churn(cluster, fault) if isinstance(fault, PodChurn) else _partition(cluster, fault)
        )
        cycle = {"repetition": repetition, "kind": fault.kind, "target_node": fault.node}
        record["cycles"].append({**cycle, "impaired_at": began_at, "recovered_at": ended_at})
        time.sleep(fault.recover_seconds)


def _noted(problems, message, call, *args):
    try:
        return call(*args)
    except nodes.RunError as error:
        problems.append(f"{message}: {error}")
    return None


def _stop(cluster, experiment, job_created):
    problems = []
    if job_created:
        delete = f"-n {nodes.WORKLOADS} delete job {nodes.TRAFFIC_JOB} --ignore-not-found"
        delete += " --cascade=foreground --timeout=60s"
        _noted(problems, "could not delete the traffic Job", cluster.kubectl, delete, 70)
    if isinstance(experiment.fault, Partition):
        node = experiment.fault.node
        _noted(problems, f"could not restore {node}", nodes.netem_clear, cluster, node)
    return problems


def _collect(cluster, files, marks, directory):
    problems = []
    for node, path, name in files:
        copied = _noted(
            problems, f"could not copy {path}", cluster.ssh, node, f"cat {shlex.quote(path)}", 300
        )
        if copied is not None:
            (directory / name).write_text(copied)
    for spool, by_node in marks.items():
        for node, marked in by_node.items():
            samples = _noted(
                problems, f"could not copy {spool}", nodes.spool_samples, cluster, node, spool, marked
            )
            if samples is not None:
                (directory / f"{node}.{Path(spool).stem}.ndjson").write_text(samples)
    return problems


def write_report(directory: Path) -> Path:
    path = directory / "report.md"
    path.write_text(as_markdown(analyse(read_run(directory))))
    return path


def check_run(directory: Path, experiment: Experiment, cluster: nodes.Cluster, files: list) -> list[str]:
    expected = [name for _, _, name in files] + [
        f"{node}.{Path(spool).stem}.ndjson" for node in cluster.edge_nodes for spool in NODE_SPOOLS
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
    if experiment.traffic == "probe" and not any(a.outcome == "success" for a in observations.attempts):
        problems.append("no probe attempt succeeded, so the run measured a path that never worked")
    if experiment.traffic == "mgen" and not observations.received:
        problems.append("no packet reached the receiver, so the run measured a path that never worked")
    return problems


def _interrupt_once(_number, _frame) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    raise KeyboardInterrupt


def run_experiment(root: Path, path: Path) -> Path:
    cluster = nodes.load_cluster(root)
    experiment = read_experiment(path, cluster.topology)
    commit = nodes.pushed_head(root)
    expected, snapshot = _deploy_and_check(cluster, root, experiment, commit)

    run_id = f"{path.stem}-{nodes.now().strftime('%Y%m%dT%H%M%SZ')}"
    directory = root / "results" / run_id
    directory.mkdir(parents=True)
    files = traffic_files(cluster, experiment, run_id)
    record = {
        "run_id": run_id,
        "experiment": {"name": path.stem, **experiment.model_dump()},
        "stack": experiment.stack,
        "commit": commit,
        "topology": cluster.topology,
        "versions": read_versions(root),
        "placement": {
            pod["metadata"]["name"]: {
                "node": pod["spec"].get("nodeName"),
                "images": [
                    s.get("imageID") for s in (pod.get("status") or {}).get("containerStatuses") or ()
                ],
            }
            for pod in snapshot.objects
            if pod["kind"] == "Pod" and pod["metadata"].get("namespace") == nodes.WORKLOADS
        },
        "clock_offsets": {node: host.clock_offset for node, host in snapshot.hosts.items()},
        "started_at": nodes.now(),
        "finished_at": None,
        "cycles": [],
        "failure": None,
    }
    manifest = directory / "run.json"
    manifest.write_text(json.dumps(record, indent=2, sort_keys=True, default=str) + "\n")
    print(f"running {run_id}", flush=True)

    marks = {spool: nodes.spool_mark(cluster, cluster.edge_nodes, spool) for spool in NODE_SPOOLS}
    for node, spooled, _ in files:
        if spooled == RECEIVER_LOG:
            cluster.ssh(node, f": > {RECEIVER_LOG}")

    failure, job_created = "", False
    signal.signal(signal.SIGINT, _interrupt_once)
    try:
        if experiment.traffic != "none":
            _start_traffic(cluster, experiment, run_id)
            job_created = True
        _measure(cluster, experiment, expected, files, record)
    except KeyboardInterrupt:
        print("interrupted: stopping the traffic and collecting what was measured", flush=True)
        failure, job_created = "interrupted", experiment.traffic != "none"
    except nodes.RunError as error:
        failure = str(error)
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        problems = _stop(cluster, experiment, job_created)

    problems += _collect(cluster, files, marks, directory)
    record["finished_at"] = nodes.now()
    record["failure"] = "\n".join(filter(None, [failure, *problems])) or None
    manifest.write_text(json.dumps(record, indent=2, sort_keys=True, default=str) + "\n")
    problems += check_run(directory, experiment, cluster, files)
    summary = "\n".join(filter(None, [failure, *problems]))
    if summary:
        record["failure"] = summary
        manifest.write_text(json.dumps(record, indent=2, sort_keys=True, default=str) + "\n")
        raise nodes.RunError(f"{run_id} failed, and what it collected is in {directory}:\n{summary}")
    for node, spooled, _ in files:
        cluster.ssh(
            node, f": > {RECEIVER_LOG}" if spooled == RECEIVER_LOG else f"rm -f {shlex.quote(spooled)}"
        )
    return directory
