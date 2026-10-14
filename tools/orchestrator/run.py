from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any

from testbed.arms import ARM_SHAPES

from . import remote
from .remote import (
    CONVERGENCE_SPOOL,
    METRICS_SPOOL,
    CommandFailed,
    Environment,
    RunError,
    Traffic,
    netem_apply,
    netem_clear,
    netem_window,
    spool_collect,
    spool_mark,
)

logger = logging.getLogger(__name__)

WORKLOAD_NAMESPACE = "testbed-system"
RECEIVER_SELECTOR = "app.kubernetes.io/name=mgen-receiver"
POD_LISTING = (
    "{range .items[*]}{.metadata.uid}{'\\t'}{.metadata.name}{'\\t'}{.status.podIP}{'\\t'}"
    "{.status.conditions[?(@.type=='Ready')].status}{'\\n'}{end}"
)

Outage = tuple[datetime, datetime]


def observe_cluster(env: Environment) -> dict[str, Any]:
    def read_or_none(arguments: str) -> str | None:
        try:
            return env.kubectl(arguments).strip("' \n") or None
        except CommandFailed as error:
            logger.warning("could not read %s: %s", arguments, error)
            return None

    try:
        answer = env.kubectl(
            "-n kubeedge get daemonset edgemesh-agent "
            "-o jsonpath='{.status.desiredNumberScheduled} {.status.numberReady}'"
        )
        desired, ready = (int(field or 0) for field in answer.strip("' \n").split(" ", 1))
    except CommandFailed as error:
        if not (error.was_answered_by_the_node and "NotFound" in str(error)):
            raise
        desired = ready = 0
    running = [
        node
        for node in sorted(set(env.node_by_traffic_role.values()))
        if env.ssh(node, "pgrep -x edgemesh-agent >/dev/null 2>&1 && echo running || echo absent").strip()
        == "running"
    ]
    receiver = f"-n {WORKLOAD_NAMESPACE} get deployment mgen-receiver"
    return {
        "desired": desired,
        "ready": ready,
        "running": running,
        "host_network": env.kubectl(f"{receiver} -o jsonpath='{{.spec.template.spec.hostNetwork}}'").strip(
            "' \n"
        )
        == "true",
        "revision": read_or_none(
            "-n flux-system get gitrepository flux-system -o jsonpath='{.status.artifact.revision}'"
        ),
        "image": read_or_none(f"{receiver} -o jsonpath='{{.spec.template.spec.containers[0].image}}'"),
    }


def require_arm(plan: dict[str, Any], state: dict[str, Any]) -> None:
    arm, shape = plan["arm"], ARM_SHAPES[plan["arm"]]
    prefix = f"plan '{plan['name']}' is the '{arm}' arm"
    if shape.edgemesh_deployed:
        if state["desired"] == 0:
            raise RunError(
                f"{prefix}, which needs EdgeMesh, but no edgemesh-agent DaemonSet is deployed. "
                "The run would measure a path that does not exist"
            )
        if state["ready"] != state["desired"]:
            raise RunError(
                f"{prefix}, but only {state['ready']} of {state['desired']} edgemesh-agents are ready. "
                "A run started now would count agent start-up as recovery time"
            )
    else:
        if state["desired"] > 0:
            raise RunError(
                f"{prefix}, which has no EdgeMesh, but an edgemesh-agent DaemonSet with "
                f"{state['desired']} agents is still deployed"
            )
        if state["running"]:
            raise RunError(
                f"{prefix}, but edgemesh-agent is still running on {state['running']} after the "
                "DaemonSet was removed, and must not be measured under a label that says it is absent"
            )
    if state["host_network"] != shape.traffic_on_host_network:
        where = "host" if state["host_network"] else "pod"
        wanted = "host" if shape.traffic_on_host_network else "pod"
        raise RunError(
            f"{prefix}, which puts the traffic pods on the {wanted} network, but the receiver "
            f"deployment is on the {where} network. The run would measure a different data path "
            "than its label claims"
        )


def partition_disrupt(env: Environment, cycle: dict[str, Any]) -> Outage:
    node = cycle["target_node"]
    began_at = remote.now()
    netem_apply(env, node, env.data_interface_of(node), cycle)
    return began_at, began_at + timedelta(seconds=cycle["hold_seconds"])


def partition_restore(env: Environment, node: str) -> None:
    netem_clear(env, node, env.data_interface_of(node))


def partition_observe(env: Environment, node: str) -> Outage:
    return netem_window(env, node, env.data_interface_of(node))


def pods_on(env: Environment, node: str) -> list[tuple[str, str, bool]]:
    listing = env.kubectl(
        f"-n {WORKLOAD_NAMESPACE} get pods -l {RECEIVER_SELECTOR} "
        f'--field-selector spec.nodeName={node} -o jsonpath="{POD_LISTING}"'
    )
    pods = [
        [field.strip() for field in line.split("\t")]
        for line in listing.strip("' \n").splitlines()
        if line.strip()
    ]
    return [(uid, name, ready == "True") for uid, name, _, ready in pods]


def only_ready_pod(env: Environment, node: str) -> tuple[str, str]:
    ready = [(uid, name) for uid, name, is_ready in pods_on(env, node) if is_ready]
    if len(ready) != 1:
        raise RunError(
            f"{len(ready)} ready pods match '{RECEIVER_SELECTOR}' on {node}, and churn needs "
            "exactly one so the outage it measures belongs to a single replacement"
        )
    return ready[0]


def churn_disrupt(env: Environment, cycle: dict[str, Any]) -> Outage:
    node = cycle["target_node"]
    uid, name = only_ready_pod(env, node)
    began_at = remote.now()
    env.kubectl(f"-n {WORKLOAD_NAMESPACE} delete pod {name} --wait=false")
    give_up_at = began_at + timedelta(seconds=cycle["ready_timeout_seconds"])
    while remote.now() < give_up_at:
        time.sleep(2)
        if any(is_ready and other != uid for other, _, is_ready in pods_on(env, node)):
            return began_at, remote.now()
    raise RunError(
        f"no pod other than {name} became ready on {node} within {cycle['ready_timeout_seconds']}s; "
        "the receiver never came back, so this cycle has no recovery time to record"
    )


DISRUPTORS = {
    "partition": (partition_disrupt, partition_restore, partition_observe),
    "pod-churn": (churn_disrupt, only_ready_pod, None),
}


def wait_for_flow(driver: Traffic) -> None:
    for _ in range(10):
        time.sleep(3)
        if driver.sent() > 0 and driver.received() > 0:
            return
    raise RunError(
        "no packet of this run's own flow reached the receiver within 30s. Either the "
        "service path is already broken, or another run is still transmitting and the "
        "measurement would belong to it rather than to this impairment"
    )


def run_cycle(env: Environment, cycle: dict[str, Any], repetition: int) -> dict[str, Any]:
    node = cycle["target_node"]
    disrupt, restore, observe = DISRUPTORS[cycle["kind"]]
    began_at, ended_at = disrupt(env, cycle)
    time.sleep(max(0.0, (ended_at - remote.now()).total_seconds()))
    restore(env, node)
    if observe:
        began_at, ended_at = observe(env, node)
    time.sleep(cycle["recover_seconds"])
    return {
        "repetition": repetition,
        "kind": cycle["kind"],
        "target_node": node,
        "impaired_at": began_at,
        "recovered_at": ended_at,
        "recovery_observed": True,
    }


def run_experiment(env: Environment, plan: dict[str, Any], run_id: str, directory: str) -> dict[str, Any]:
    traffic = plan["traffic"]
    driver = Traffic(env, traffic, run_id) if traffic["kind"] != "none" else None
    state = observe_cluster(env)
    require_arm(plan, state)
    record: dict[str, Any] = {
        "plan_name": plan["name"],
        "environment": plan["environment"],
        "arm": plan["arm"],
        "traffic_kind": traffic["kind"],
        "protocol": traffic.get("protocol"),
        "git_revision": state["revision"],
        "edge_image_tag": state["image"],
        "started_at": remote.now(),
        "finished_at": None,
        "cycles": [],
    }
    convergence_nodes = tuple(sorted(env.ssh_user_by_node))
    metrics_marks = spool_mark(env, env.edge_nodes, METRICS_SPOOL)
    convergence_marks = spool_mark(env, convergence_nodes, CONVERGENCE_SPOOL)

    seen = 0

    def require_sender_moved_on(before: str) -> None:
        nonlocal seen
        if traffic["kind"] != "mgen":
            return
        emitted = driver.sent()
        if emitted <= seen:
            raise RunError(
                f"the sender has emitted {emitted} packets and had already emitted {seen} when this "
                f"run last looked, so the flow died before {before}. Every phase after this point "
                "would report a delivery ratio for traffic that was never sent"
            )
        seen = emitted

    if driver:
        driver.start(traffic.get("script"), traffic["duration_seconds"])
    try:
        if traffic["kind"] == "mgen":
            wait_for_flow(driver)
        if plan["baseline_seconds"] > 0:
            time.sleep(plan["baseline_seconds"])
        for repetition in range(1, plan["repetitions"] + 1):
            for cycle in plan["cycles"]:
                require_sender_moved_on(f"repetition {repetition} could disrupt {cycle['target_node']}")
                record["cycles"].append(run_cycle(env, cycle, repetition))
        require_sender_moved_on("the run finished")
    finally:
        if driver:
            driver.stop()
        for kind, node in {(cycle["kind"], cycle["target_node"]) for cycle in record["cycles"]}:
            try:
                DISRUPTORS[kind][1](env, node)
            except Exception as error:
                logger.error("could not restore %s after a %s cycle: %s", node, kind, error)

    record["collected_logs"] = driver.collect(directory) if driver else []
    record["collected_node_metrics"] = spool_collect(
        env, METRICS_SPOOL, metrics_marks, directory, require_samples=True
    )
    record["collected_convergence"] = spool_collect(env, CONVERGENCE_SPOOL, convergence_marks, directory)
    record["finished_at"] = remote.now()
    return record
