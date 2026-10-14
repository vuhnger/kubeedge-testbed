from __future__ import annotations

import logging
from dataclasses import dataclass

from testbed.arms import ARM_SHAPES

from .drivers import CommandFailed, KubectlOnCloudNode, RemoteShell

logger = logging.getLogger(__name__)

EDGEMESH_NAMESPACE = "kubeedge"
EDGEMESH_AGENT_DAEMONSET = "edgemesh-agent"
EDGEMESH_AGENT_PROCESS = "edgemesh-agent"
WORKLOAD_NAMESPACE = "testbed-system"
TRAFFIC_RECEIVER_DEPLOYMENT = "mgen-receiver"
TRAFFIC_RECEIVER_POD_SELECTOR = "app.kubernetes.io/name=mgen-receiver"
FLUX_NAMESPACE = "flux-system"
FLUX_GIT_REPOSITORY = "flux-system"
KUBERNETES_NOT_FOUND = "NotFound"


class ArmMismatch(RuntimeError):
    pass


@dataclass(frozen=True)
class ClusterState:
    edgemesh_agents_desired: int
    edgemesh_agents_ready: int
    nodes_still_running_edgemesh: tuple[str, ...]
    traffic_pods_on_host_network: bool
    deployed_revision: str | None
    edge_image: str | None


@dataclass(frozen=True)
class KubectlClusterStateProbe:
    kubectl: KubectlOnCloudNode
    shell: RemoteShell
    traffic_nodes: tuple[str, ...]

    def observe(self) -> ClusterState:
        desired, ready = self._edgemesh_agent_counts()
        return ClusterState(
            edgemesh_agents_desired=desired,
            edgemesh_agents_ready=ready,
            nodes_still_running_edgemesh=self._nodes_running_the_agent_process(),
            traffic_pods_on_host_network=self._receiver_is_on_the_host_network(),
            deployed_revision=self._read_or_none(
                f"-n {FLUX_NAMESPACE} get gitrepository {FLUX_GIT_REPOSITORY} "
                "-o jsonpath='{.status.artifact.revision}'"
            ),
            edge_image=self._read_or_none(
                f"-n {WORKLOAD_NAMESPACE} get deployment {TRAFFIC_RECEIVER_DEPLOYMENT} "
                "-o jsonpath='{.spec.template.spec.containers[0].image}'"
            ),
        )

    def _edgemesh_agent_counts(self) -> tuple[int, int]:
        try:
            answer = self.kubectl.read(
                f"-n {EDGEMESH_NAMESPACE} get daemonset {EDGEMESH_AGENT_DAEMONSET} "
                "-o jsonpath='{.status.desiredNumberScheduled} {.status.numberReady}'"
            )
        except CommandFailed as error:
            if error.was_answered_by_the_node and KUBERNETES_NOT_FOUND in str(error):
                return 0, 0
            raise
        desired, ready = (int(field or 0) for field in answer.strip("' \n").split(" ", 1))
        return desired, ready

    def _nodes_running_the_agent_process(self) -> tuple[str, ...]:
        running: list[str] = []
        for node in self.traffic_nodes:
            answer = self.shell.read(
                node,
                f"pgrep -x {EDGEMESH_AGENT_PROCESS} >/dev/null 2>&1 && echo running || echo absent",
            )
            if answer.strip() == "running":
                running.append(node)
        return tuple(running)

    def _receiver_is_on_the_host_network(self) -> bool:
        answer = self.kubectl.read(
            f"-n {WORKLOAD_NAMESPACE} get deployment {TRAFFIC_RECEIVER_DEPLOYMENT} "
            "-o jsonpath='{.spec.template.spec.hostNetwork}'"
        )
        return answer.strip("' \n") == "true"

    def _read_or_none(self, arguments: str) -> str | None:
        try:
            answer = self.kubectl.read(arguments).strip("' \n")
        except CommandFailed as error:
            logger.warning("could not read %s: %s", arguments, error)
            return None
        return answer or None


def require_cluster_to_match(plan_name: str, arm: str, state: ClusterState) -> None:
    shape = ARM_SHAPES[arm]
    if shape.edgemesh_deployed:
        _require_every_agent_ready(plan_name, arm, state)
    else:
        _require_no_agent_anywhere(plan_name, arm, state)
    if state.traffic_pods_on_host_network != shape.traffic_on_host_network:
        where = "host" if state.traffic_pods_on_host_network else "pod"
        wanted = "host" if shape.traffic_on_host_network else "pod"
        raise ArmMismatch(
            f"plan '{plan_name}' is the '{arm}' arm, which puts the traffic pods on the {wanted} "
            f"network, but the receiver deployment is on the {where} network. The run would "
            "measure a different data path than its label claims"
        )


def _require_every_agent_ready(plan_name: str, arm: str, state: ClusterState) -> None:
    if state.edgemesh_agents_desired == 0:
        raise ArmMismatch(
            f"plan '{plan_name}' is the '{arm}' arm, which needs EdgeMesh, but no edgemesh-agent "
            "DaemonSet is deployed. The run would measure a path that does not exist"
        )
    if state.edgemesh_agents_ready != state.edgemesh_agents_desired:
        raise ArmMismatch(
            f"plan '{plan_name}' is the '{arm}' arm, but only {state.edgemesh_agents_ready} of "
            f"{state.edgemesh_agents_desired} edgemesh-agents are ready. A run started now would "
            "count agent start-up as recovery time"
        )


def _require_no_agent_anywhere(plan_name: str, arm: str, state: ClusterState) -> None:
    if state.edgemesh_agents_desired > 0:
        raise ArmMismatch(
            f"plan '{plan_name}' is the '{arm}' arm, which has no EdgeMesh, but an edgemesh-agent "
            f"DaemonSet with {state.edgemesh_agents_desired} agents is still deployed"
        )
    if state.nodes_still_running_edgemesh:
        raise ArmMismatch(
            f"plan '{plan_name}' is the '{arm}' arm, but edgemesh-agent is still running on "
            f"{list(state.nodes_still_running_edgemesh)} after the DaemonSet was removed. An agent "
            "outliving its DaemonSet on a disconnected edge is exactly what this testbed studies, "
            "and must not be measured under a label that says it is absent"
        )
