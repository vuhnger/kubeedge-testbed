from __future__ import annotations

from collections.abc import Callable

import pytest
from orchestrator import drivers
from orchestrator.cluster import ArmMismatch, KubectlClusterStateProbe, require_cluster_to_match
from orchestrator.drivers import CommandFailed, KubectlOnCloudNode, RemoteShell
from orchestrator.ports import ClusterState

CLOUD = "cloud"
SENDER = "edge-1"
RECEIVER = "edge-2"

DAEMONSET_QUERY = "get daemonset edgemesh-agent"
HOST_NETWORK_QUERY = "hostNetwork"
REVISION_QUERY = "get gitrepository"
IMAGE_QUERY = "containers[0].image"
PROCESS_QUERY = "pgrep -x edgemesh-agent"

Answer = Callable[[str], str]


def a_cluster(
    agents_desired: int = 3,
    agents_ready: int = 3,
    nodes_running_edgemesh: tuple[str, ...] = (),
    on_host_network: bool = False,
) -> ClusterState:
    return ClusterState(
        edgemesh_agents_desired=agents_desired,
        edgemesh_agents_ready=agents_ready,
        nodes_still_running_edgemesh=nodes_running_edgemesh,
        traffic_pods_on_host_network=on_host_network,
        deployed_revision="main@sha1:abc123",
        edge_image="ghcr.io/vuhnger/mgen:0.10.0",
    )


def test_an_edgemesh_plan_is_refused_when_no_agent_is_ready() -> None:
    with pytest.raises(ArmMismatch, match="only 0 of 3 edgemesh-agents are ready"):
        require_cluster_to_match("plan", "edgemesh", a_cluster(agents_ready=0))


def test_an_edgemesh_plan_is_refused_when_edgemesh_is_not_deployed_at_all() -> None:
    with pytest.raises(ArmMismatch, match="no edgemesh-agent DaemonSet is deployed"):
        require_cluster_to_match("plan", "edgemesh", a_cluster(agents_desired=0, agents_ready=0))


def test_a_platform_less_plan_is_refused_while_an_agent_still_runs_on_a_traffic_node() -> None:
    lingering = a_cluster(
        agents_desired=0,
        agents_ready=0,
        nodes_running_edgemesh=(RECEIVER,),
        on_host_network=True,
    )

    with pytest.raises(ArmMismatch, match="still running on \\['edge-2'\\]"):
        require_cluster_to_match("plan", "platform-less", lingering)


def test_a_platform_less_plan_is_refused_while_the_daemonset_is_still_deployed() -> None:
    with pytest.raises(ArmMismatch, match="DaemonSet with 3 agents is still deployed"):
        require_cluster_to_match("plan", "platform-less", a_cluster(on_host_network=True))


def test_a_direct_plan_is_refused_when_the_receiver_is_on_the_pod_network() -> None:
    with pytest.raises(ArmMismatch, match="receiver deployment is on the pod network"):
        require_cluster_to_match("plan", "direct", a_cluster(on_host_network=False))


def test_an_edgemesh_plan_is_refused_when_the_receiver_bypasses_the_mesh() -> None:
    with pytest.raises(ArmMismatch, match="receiver deployment is on the host network"):
        require_cluster_to_match("plan", "edgemesh", a_cluster(on_host_network=True))


@pytest.mark.parametrize(
    ("arm", "state"),
    [
        ("edgemesh", a_cluster()),
        ("direct", a_cluster(on_host_network=True)),
        ("platform-less", a_cluster(agents_desired=0, agents_ready=0, on_host_network=True)),
    ],
)
def test_a_cluster_shaped_like_the_arm_is_accepted(arm: str, state: ClusterState) -> None:
    require_cluster_to_match("plan", arm, state)


def a_probe() -> KubectlClusterStateProbe:
    shell = RemoteShell(
        ssh_user_by_node={CLOUD: "ubuntu", SENDER: "root", RECEIVER: "root"},
        address_by_node={CLOUD: "10.0.0.1", SENDER: "10.0.0.2", RECEIVER: "10.0.0.3"},
    )
    return KubectlClusterStateProbe(
        kubectl=KubectlOnCloudNode(shell=shell, cloud_node=CLOUD),
        shell=shell,
        traffic_nodes=(SENDER, RECEIVER),
    )


def answering(monkeypatch, answer: Answer) -> None:
    monkeypatch.setattr(drivers, "run_command", lambda argv, timeout_seconds: answer(argv[-1]))


def a_healthy_edgemesh_cluster(command: str) -> str:
    if DAEMONSET_QUERY in command:
        return "'3 3'"
    if HOST_NETWORK_QUERY in command:
        return "''"
    if REVISION_QUERY in command:
        return "'main@sha1:abc123'"
    if IMAGE_QUERY in command:
        return "'ghcr.io/vuhnger/mgen:0.10.0'"
    if PROCESS_QUERY in command:
        return "running\n"
    raise AssertionError(f"unexpected command {command}")


def test_the_probe_reads_the_agents_the_network_and_the_deployed_revision(monkeypatch) -> None:
    answering(monkeypatch, a_healthy_edgemesh_cluster)

    state = a_probe().observe()

    assert state == ClusterState(
        edgemesh_agents_desired=3,
        edgemesh_agents_ready=3,
        nodes_still_running_edgemesh=(SENDER, RECEIVER),
        traffic_pods_on_host_network=False,
        deployed_revision="main@sha1:abc123",
        edge_image="ghcr.io/vuhnger/mgen:0.10.0",
    )


def test_a_daemonset_the_node_reports_as_missing_is_read_as_no_edgemesh(monkeypatch) -> None:
    def a_cluster_without_edgemesh(command: str) -> str:
        if DAEMONSET_QUERY in command:
            raise CommandFailed('daemonsets.apps "edgemesh-agent" NotFound', exit_code=1)
        if PROCESS_QUERY in command:
            return "absent\n"
        if HOST_NETWORK_QUERY in command:
            return "'true'"
        return "''"

    answering(monkeypatch, a_cluster_without_edgemesh)

    state = a_probe().observe()

    assert (state.edgemesh_agents_desired, state.edgemesh_agents_ready) == (0, 0)
    assert state.nodes_still_running_edgemesh == ()
    assert state.traffic_pods_on_host_network is True


def test_an_unreachable_cloud_node_is_not_read_as_no_edgemesh(monkeypatch) -> None:
    def the_cloud_node_is_unreachable(command: str) -> str:
        raise CommandFailed("ssh: connect to host 10.0.0.1: No route to host", exit_code=255)

    answering(monkeypatch, the_cloud_node_is_unreachable)

    with pytest.raises(CommandFailed, match="No route to host"):
        a_probe().observe()


def test_a_kubectl_error_other_than_not_found_is_not_read_as_no_edgemesh(monkeypatch) -> None:
    def the_apiserver_refuses(command: str) -> str:
        if DAEMONSET_QUERY in command:
            raise CommandFailed("error: You must be logged in to the server (Unauthorized)", exit_code=1)
        return "''"

    answering(monkeypatch, the_apiserver_refuses)

    with pytest.raises(CommandFailed, match="Unauthorized"):
        a_probe().observe()


def test_a_missing_revision_leaves_the_field_empty_rather_than_failing_the_run(monkeypatch) -> None:
    def flux_is_not_installed(command: str) -> str:
        if REVISION_QUERY in command:
            raise CommandFailed('gitrepositories "flux-system" NotFound', exit_code=1)
        return a_healthy_edgemesh_cluster(command)

    answering(monkeypatch, flux_is_not_installed)

    state = a_probe().observe()

    assert state.deployed_revision is None
    assert state.edge_image == "ghcr.io/vuhnger/mgen:0.10.0"
