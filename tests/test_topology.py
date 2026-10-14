from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment
from testbed.renderers import render_all
from testbed.topology import TopologyError, load_topology
from testbed.versions import load_versions

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TOPOLOGY_FILES = sorted((REPOSITORY_ROOT / "topology").glob("*.yaml"))
MOVING_IMAGE_TAGS = ("main", "latest", "")
EDGE_METRICS_COLLECTOR_DAEMONSET = yaml.safe_load(
    (REPOSITORY_ROOT / "workloads/base/edge-metrics-collector/daemonset.yaml").read_text()
)
SERVICE_STATE_DAEMONSET = yaml.safe_load(
    (REPOSITORY_ROOT / "workloads/base/service-probe/state.yaml").read_text()
)
SERVICE_PROBE_DEPLOYMENT = yaml.safe_load(
    (REPOSITORY_ROOT / "workloads/base/service-probe/probe.yaml").read_text()
)

MINIMAL_TOPOLOGY = {
    "environment": "unit",
    "provider": "physical",
    "ssh": {"key_pair": "test", "user_by_os": {"openwrt": "root", "debian": "debian"}},
    "nodes": [
        {"name": "unit-cloud-1", "role": "cloud", "os": "debian", "placement": {"address": "10.0.0.1"}},
        {"name": "unit-edge-1", "role": "edge", "os": "openwrt", "placement": {"address": "10.0.0.2"}},
    ],
}


def write_topology(directory: Path, document: dict) -> Path:
    path = directory / "unit.yaml"
    path.write_text(yaml.safe_dump(document))
    return path


@pytest.mark.parametrize("path", TOPOLOGY_FILES, ids=lambda path: path.stem)
def test_every_committed_topology_renders_to_files_on_disk(path: Path) -> None:
    for relative_path, content in render_all(load_topology(path)).items():
        target = REPOSITORY_ROOT / relative_path
        assert target.exists(), f"{relative_path} is missing; run 'uv run testbed generate'"
        assert target.read_text() == content, f"{relative_path} is stale; run 'uv run testbed generate'"


def test_duplicate_node_names_are_rejected(tmp_path: Path) -> None:
    document = {**MINIMAL_TOPOLOGY, "nodes": MINIMAL_TOPOLOGY["nodes"] + [MINIMAL_TOPOLOGY["nodes"][1]]}
    with pytest.raises(TopologyError, match="appears twice"):
        load_topology(write_topology(tmp_path, document))


def test_a_topology_without_an_edge_node_is_rejected(tmp_path: Path) -> None:
    document = {**MINIMAL_TOPOLOGY, "nodes": [MINIMAL_TOPOLOGY["nodes"][0]]}
    with pytest.raises(TopologyError, match="role 'edge'"):
        load_topology(write_topology(tmp_path, document))


def test_two_cloud_nodes_are_rejected(tmp_path: Path) -> None:
    second_cloud = {**MINIMAL_TOPOLOGY["nodes"][0], "name": "unit-cloud-2"}
    document = {**MINIMAL_TOPOLOGY, "nodes": MINIMAL_TOPOLOGY["nodes"] + [second_cloud]}
    with pytest.raises(TopologyError, match="exactly one node with role 'cloud'"):
        load_topology(write_topology(tmp_path, document))


def test_physical_node_without_an_address_is_rejected(tmp_path: Path) -> None:
    edge_without_address = {"name": "unit-edge-1", "role": "edge", "os": "openwrt"}
    document = {**MINIMAL_TOPOLOGY, "nodes": [MINIMAL_TOPOLOGY["nodes"][0], edge_without_address]}
    with pytest.raises(TopologyError, match=r"placement\.address"):
        load_topology(write_topology(tmp_path, document))


def test_openstack_node_without_a_flavor_is_rejected(tmp_path: Path) -> None:
    document = {**MINIMAL_TOPOLOGY, "provider": "openstack"}
    with pytest.raises(TopologyError, match=r"placement\.flavor"):
        load_topology(write_topology(tmp_path, document))


def test_a_node_with_an_os_that_has_no_ssh_user_is_rejected(tmp_path: Path) -> None:
    document = {**MINIMAL_TOPOLOGY, "ssh": {"key_pair": "test", "user_by_os": {"debian": "debian"}}}
    with pytest.raises(TopologyError, match="no ssh user configured"):
        load_topology(write_topology(tmp_path, document))


def test_a_physical_topology_renders_no_terraform_variables(tmp_path: Path) -> None:
    rendered = render_all(load_topology(write_topology(tmp_path, MINIMAL_TOPOLOGY)))
    assert not any("terraform" in relative_path for relative_path in rendered)


ENVIRONMENT_DIRECTORIES = (
    "clusters/{environment}",
    "platform/overlays/{environment}",
    "workloads/overlays/{environment}",
)


@pytest.mark.parametrize("path", TOPOLOGY_FILES, ids=lambda path: path.stem)
def test_a_topology_that_declares_a_cluster_has_every_overlay(path: Path) -> None:
    topology = load_topology(path)
    if not topology.cluster:
        pytest.skip(f"{path.stem} declares no cluster section")

    for template in ENVIRONMENT_DIRECTORIES:
        directory = REPOSITORY_ROOT / template.format(environment=topology.environment)
        kustomization = directory / "kustomization.yaml"
        assert kustomization.exists(), (
            f"{topology.environment} declares a cluster but {kustomization.relative_to(REPOSITORY_ROOT)} "
            "is missing, so Flux cannot deploy it"
        )


def test_the_image_builder_knows_every_supported_variant() -> None:
    from testbed.topology import SUPPORTED_IMAGE_VARIANTS

    build_script = (REPOSITORY_ROOT / "images" / "openwrt" / "build.sh").read_text()
    for variant in SUPPORTED_IMAGE_VARIANTS:
        assert f"  {variant})" in build_script, (
            f"images/openwrt/build.sh has no case branch for the '{variant}' variant, "
            "so a topology can reference an image nothing builds"
        )


@pytest.mark.parametrize("path", TOPOLOGY_FILES, ids=lambda path: path.stem)
def test_physical_openwrt_nodes_declare_an_image_variant(path: Path) -> None:
    topology = load_topology(path)
    if topology.provider != "physical":
        pytest.skip(f"{path.stem} is not a physical environment")

    for node in topology.nodes:
        if node.operating_system != "openwrt":
            continue
        assert node.placement.get("image_variant"), (
            f"{node.name} runs OpenWrt on physical hardware but declares no "
            "placement.image_variant, so nothing says which image to flash"
        )


def test_a_topology_with_a_sender_but_no_receiver_is_rejected(tmp_path: Path) -> None:
    document = dict(MINIMAL_TOPOLOGY)
    document["nodes"] = [
        dict(MINIMAL_TOPOLOGY["nodes"][0]),
        {**MINIMAL_TOPOLOGY["nodes"][1], "labels": {"testbed.thesis.uio.no/traffic-role": "sender"}},
    ]
    with pytest.raises(TopologyError, match="counterpart"):
        load_topology(write_topology(tmp_path, document))


@pytest.mark.parametrize("path", TOPOLOGY_FILES, ids=lambda path: path.stem)
def test_openstack_topologies_name_an_edge_image_built_from_the_pinned_release(path: Path) -> None:
    topology = load_topology(path)
    if topology.provider != "openstack":
        return
    versions = load_versions(REPOSITORY_ROOT)
    expected_prefix = f"openwrt-{versions['OPENWRT_RELEASE']}-{versions['OPENWRT_TARGET'].replace('/', '-')}-"
    edge_image = topology.provider_settings.get("edge_image", "")
    assert edge_image.startswith(expected_prefix), (
        f"{path.name} names edge image '{edge_image}', which was not built from "
        f"OpenWrt {versions['OPENWRT_RELEASE']}; publish a new image with "
        "scripts/publish-openwrt-image.sh and update the topology"
    )


def _pod_specs_in(document: dict) -> list[dict]:
    template = (document.get("spec") or {}).get("template") or {}
    spec = template.get("spec")
    return [spec] if isinstance(spec, dict) else []


@pytest.mark.parametrize(
    "path",
    sorted((REPOSITORY_ROOT / "workloads").rglob("*.yaml")),
    ids=lambda path: str(path.relative_to(REPOSITORY_ROOT)),
)
def test_workloads_that_schedule_on_edge_nodes_are_labelled_for_edge_dns(path: Path) -> None:
    for document in yaml.safe_load_all(path.read_text()):
        if not isinstance(document, dict):
            continue
        for pod_spec in _pod_specs_in(document):
            selector = pod_spec.get("nodeSelector") or {}
            selects_edge = selector.get("testbed.thesis.uio.no/role") == "edge" or any(
                key == "testbed.thesis.uio.no/traffic-role" for key in selector
            )
            if not selects_edge:
                continue
            if pod_spec.get("dnsPolicy") == "Default":
                continue
            labels = (document.get("metadata") or {}).get("labels") or {}
            assert labels.get("testbed.thesis.uio.no/schedules-on") == "edge", (
                f"{document.get('kind')}/{document['metadata']['name']} selects an edge node but "
                "carries no 'testbed.thesis.uio.no/schedules-on: edge' label, so the edge-dns "
                "component will not give it a resolver that answers without the control plane"
            )


def go_spool_path(source: str, constant: str) -> Path:
    match = re.search(rf'\b{constant}\s*=\s*"([^"]+)"', (REPOSITORY_ROOT / source).read_text())
    assert match, f"{constant} is not declared in {source}"
    return Path(match.group(1))


def test_the_metrics_collector_runs_as_the_user_that_owns_its_spool() -> None:
    defaults_path = REPOSITORY_ROOT / "infra/ansible/roles/edge_node/defaults/main.yaml"

    container = EDGE_METRICS_COLLECTOR_DAEMONSET["spec"]["template"]["spec"]["containers"][0]
    declared_user = container["securityContext"]["runAsUser"]

    expected_owner = yaml.safe_load(defaults_path.read_text())["edge_spool_owner_uid"]

    assert declared_user == expected_owner, (
        f"the collector runs as {declared_user} but the role gives its spool directory to "
        f"{expected_owner}, so it cannot write the samples it collects"
    )


def test_the_role_gives_the_root_state_sampler_a_spool_file_it_can_append_to() -> None:
    defaults_path = REPOSITORY_ROOT / "infra/ansible/roles/edge_node/defaults/main.yaml"
    defaults = yaml.safe_load(defaults_path.read_text())

    container = SERVICE_STATE_DAEMONSET["spec"]["template"]["spec"]["containers"][0]
    spool_path = go_spool_path("workloads/service-probe/main.go", "stateSpoolPath")

    assert container["securityContext"]["runAsUser"] == 0
    assert str(spool_path.parent) == defaults["edge_spool_directory"]
    assert spool_path.name in defaults["edge_root_spool_files"], (
        f"root without DAC_OVERRIDE cannot create {spool_path.name} in a directory owned by "
        f"{defaults['edge_spool_owner_uid']}, so the role must create it root-owned"
    )


def test_the_role_caps_every_spool_that_a_sampler_appends_to_for_the_life_of_the_node() -> None:
    role = REPOSITORY_ROOT / "infra/ansible/roles/edge_node"
    defaults = yaml.safe_load((role / "defaults/main.yaml").read_text())
    tasks = yaml.safe_load((role / "tasks/main.yaml").read_text())
    capped = next(task for task in tasks if "spool that outgrows its cap" in task["name"])

    assert "{{ edge_spool_directory }}/*.ndjson" in capped["ansible.builtin.raw"]
    assert "{{ edge_spool_cap_bytes }}" in capped["ansible.builtin.raw"]
    assert '[ "$(readlink /proc/$$/fd/3)" != "$spool" ] ||' in capped["ansible.builtin.raw"], (
        "the spool directory belongs to the non-root workloads, so a root cron that follows a symlink "
        "they plant or swap in there would empty any file on the node"
    )
    assert ": > /proc/$$/fd/3" in capped["ansible.builtin.raw"]
    assert '3< "$spool"' in capped["ansible.builtin.raw"], (
        "opening the spool for writing would create the target of a dangling symlink as root"
    )
    for source, constant in (
        ("workloads/edge-metrics-collector/main.go", "spoolPath"),
        ("workloads/service-probe/main.go", "stateSpoolPath"),
    ):
        spool_path = go_spool_path(source, constant)
        assert (
            str(spool_path.parent) == defaults["edge_spool_directory"] and spool_path.suffix == ".ndjson"
        ), (
            f"{spool_path} grows for as long as the node runs, and outside the capped glob it fills the "
            "1.9 GB OpenWrt root until every later write on the node, the netem programs included, comes "
            "out empty"
        )


def test_the_state_sampler_runs_as_root_with_every_capability_dropped() -> None:
    container = SERVICE_STATE_DAEMONSET["spec"]["template"]["spec"]["containers"][0]
    security_context = container["securityContext"]

    assert security_context["runAsUser"] == 0, (
        "the state sampler reads /proc, conntrack and the tunnel sockets, which it cannot see "
        "without running as root on the host network"
    )
    assert "ALL" in security_context["capabilities"]["drop"], (
        "root with no capabilities dropped keeps privileges the sampler never uses, so every "
        "linux capability must be dropped even though it runs as uid 0"
    )
    assert security_context["readOnlyRootFilesystem"] is True, (
        "the sampler only appends to its host spool mount, so its own root filesystem must be read only"
    )


def test_the_probe_runs_as_the_user_that_owns_its_spool() -> None:
    defaults_path = REPOSITORY_ROOT / "infra/ansible/roles/edge_node/defaults/main.yaml"

    container = SERVICE_PROBE_DEPLOYMENT["spec"]["template"]["spec"]["containers"][0]
    declared_user = container["securityContext"]["runAsUser"]

    expected_owner = yaml.safe_load(defaults_path.read_text())["edge_spool_owner_uid"]

    assert declared_user == expected_owner, (
        f"the probe runs as {declared_user} but the role gives its spool directory to "
        f"{expected_owner}, so it cannot write the per-run spools it produces"
    )


def test_the_spool_lives_outside_the_tmpfs_that_openwrt_mounts_on_var() -> None:
    volumes = EDGE_METRICS_COLLECTOR_DAEMONSET["spec"]["template"]["spec"]["volumes"]
    spool = next(volume for volume in volumes if volume["name"] == "spool")

    assert not spool["hostPath"]["path"].startswith("/var/"), (
        "OpenWrt symlinks /var to /tmp, which is tmpfs, so a spool under /var is lost on every "
        "reboot and its ownership resets, which is exactly when the samples matter most"
    )


@pytest.mark.parametrize(
    "path",
    sorted((REPOSITORY_ROOT / "workloads/overlays").rglob("kustomization.yaml")),
    ids=lambda path: str(path.relative_to(REPOSITORY_ROOT)),
)
def test_every_overlay_pins_images_to_a_commit(path: Path) -> None:
    document = yaml.safe_load(path.read_text()) or {}
    for image in document.get("images") or []:
        tag = image.get("newTag", "")
        assert tag not in MOVING_IMAGE_TAGS, (
            f"{path.name} points {image['name']} at '{tag}', which moves, so a run cannot be "
            "reproduced and the promotion gate would not test what staging ran"
        )


@pytest.mark.parametrize("path", TOPOLOGY_FILES, ids=lambda path: path.stem)
def test_every_environment_gives_the_edgemesh_agents_a_relay_node(path: Path) -> None:
    topology = load_topology(path)
    if not topology.shape.edgemesh_deployed:
        pytest.skip(f"{path.stem} runs the '{topology.arm}' arm, which deploys no EdgeMesh")
    rendered = render_all(topology)

    values = yaml.safe_load(rendered[f"platform/overlays/{path.stem}/edgemesh-values.yaml"])
    relays = values["spec"]["values"]["agent"]["relayNodes"]

    assert relays, (
        "without a relay the libp2p peers never find each other, and every cross-node service "
        "dial fails with 'failed to find any peer in table' while the pods all look healthy"
    )
    assert relays[0]["advertiseAddress"]


def a_cluster_topology(arm: str) -> dict:
    return {**MINIMAL_TOPOLOGY, "cluster": {"advertise_address": "10.0.0.1", "arm": arm}}


def test_a_platform_less_topology_renders_no_edgemesh_release_and_no_edge_dns(tmp_path: Path) -> None:
    rendered = render_all(load_topology(write_topology(tmp_path, a_cluster_topology("platform-less"))))

    platform = yaml.safe_load(rendered["platform/overlays/unit/kustomization.yaml"])
    workloads = yaml.safe_load(rendered["workloads/overlays/unit/generated/kustomization.yaml"])

    assert "platform/overlays/unit/edgemesh-values.yaml" not in rendered
    assert all("edgemesh" not in resource for resource in platform["resources"]), (
        "with the HelmRelease still in the overlay Flux would keep EdgeMesh installed and the "
        "arm guard would refuse every platform-less plan"
    )
    assert "components" not in workloads, (
        "edge-dns points the pods at the EdgeMesh resolver, which does not exist in this arm"
    )


def test_a_direct_topology_puts_the_traffic_pods_on_the_host_network(tmp_path: Path) -> None:
    rendered = render_all(load_topology(write_topology(tmp_path, a_cluster_topology("direct"))))

    workloads = yaml.safe_load(rendered["workloads/overlays/unit/generated/kustomization.yaml"])
    patch = yaml.safe_load(rendered["workloads/overlays/unit/generated/traffic-network.yaml"])

    assert workloads["patches"][0]["target"]["labelSelector"] == "testbed.thesis.uio.no/traffic-endpoint=mgen"
    assert {"op": "add", "path": "/spec/template/spec/hostNetwork", "value": True} in patch, (
        "on the pod network the sender's packets to the receiver's node address are never "
        "masqueraded and the reply has no route back, so a direct run would deliver nothing"
    )
    assert "platform/overlays/unit/edgemesh-values.yaml" in rendered


def test_a_generated_file_left_over_from_another_arm_is_reported_as_drift(tmp_path: Path) -> None:
    from testbed.renderers import leftover_paths

    topology = load_topology(write_topology(tmp_path, a_cluster_topology("edgemesh")))

    assert leftover_paths(topology, render_all(topology)) == [
        "workloads/overlays/unit/generated/traffic-network.yaml"
    ], "a stale host-network patch would keep bypassing the mesh after the arm was switched back"


def test_a_topology_with_an_unknown_arm_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(TopologyError, match=r"cluster\.arm 'mesh-less'"):
        load_topology(write_topology(tmp_path, a_cluster_topology("mesh-less")))


@pytest.mark.parametrize("path", TOPOLOGY_FILES, ids=lambda path: path.stem)
def test_an_environment_with_a_smoke_gate_keeps_the_edgemesh_arm(path: Path) -> None:
    topology = load_topology(path)
    smoke = REPOSITORY_ROOT / "workloads/overlays" / topology.environment / "smoke"
    if not smoke.exists():
        pytest.skip(f"{path.stem} has no smoke gate")

    assert topology.shape.edgemesh_deployed, (
        "the smoke job dials the receiver through its Service, which only EdgeMesh serves on the "
        "edge; without it every promotion would fail at the gate rather than at the cause"
    )


@pytest.mark.parametrize(
    "path",
    sorted((REPOSITORY_ROOT / "workloads/base/mgen").glob("*.yaml")),
    ids=lambda path: path.stem,
)
def test_every_traffic_deployment_carries_the_traffic_endpoint_label(path: Path) -> None:
    for document in yaml.safe_load_all(path.read_text()):
        if not isinstance(document, dict) or document.get("kind") != "Deployment":
            continue
        labels = document["metadata"].get("labels") or {}
        assert labels.get("testbed.thesis.uio.no/traffic-endpoint") == "mgen", (
            f"{document['metadata']['name']} would stay on the pod network under the direct arm "
            "and the run would measure a path its label does not claim"
        )


def test_an_environment_without_an_advertise_address_is_refused(tmp_path: Path) -> None:
    document = dict(MINIMAL_TOPOLOGY)
    document["cluster"] = {"edge_node_limit": 10}

    with pytest.raises(ValueError, match="advertise_address"):
        render_all(load_topology(write_topology(tmp_path, document)))


MGEN_SCRIPTS = sorted((REPOSITORY_ROOT / "workloads" / "base" / "mgen" / "scripts").glob("*.mgn"))


@pytest.mark.parametrize("path", MGEN_SCRIPTS, ids=lambda path: path.stem)
def test_a_traffic_script_takes_its_duration_from_the_plan(path: Path) -> None:
    lines = [line.split() for line in path.read_text().splitlines() if line.strip()]
    starts = [fields for fields in lines if len(fields) > 1 and fields[1] == "ON"]
    stops = [fields for fields in lines if len(fields) > 1 and fields[1] == "OFF"]

    if not starts:
        assert not stops, f"{path.name} stops a flow it never started"
        return

    assert stops, f"{path.name} starts a flow and never stops it, so the run would outlive the plan"
    for fields in stops:
        assert fields[0] == "MGEN_DURATION", (
            f"{path.name} stops the flow at a literal {fields[0]}s. The plan already bounds the "
            "run, so a second shorter bound inside the script wins silently and every phase after "
            "it reports a delivery ratio for traffic that was never sent"
        )


EDGE_NODE_TASKS = yaml.safe_load(
    (REPOSITORY_ROOT / "infra/ansible/roles/edge_node/tasks/main.yaml").read_text()
)


@pytest.mark.parametrize(
    "task",
    [task for task in EDGE_NODE_TASKS if "'changed' in" in str(task.get("changed_when"))],
    ids=lambda task: task["name"],
)
def test_an_edge_task_that_reports_unchanged_is_not_counted_as_changed(task: dict) -> None:
    variable = task["register"]
    condition = Environment().compile_expression(task["changed_when"])

    assert not condition({variable: {"stdout": "unchanged\r\n", "stdout_lines": ["unchanged"]}})
    assert condition({variable: {"stdout": "changed\r\n", "stdout_lines": ["changed"]}})


def test_the_edgecore_configuration_is_left_alone_when_only_the_join_token_rotated(tmp_path: Path) -> None:
    task = next(task for task in EDGE_NODE_TASKS if task["name"] == "Write the edgecore configuration")
    script = task["ansible.builtin.raw"].replace("/etc/kubeedge/config", str(tmp_path))

    def provision(address: str, token: str) -> str:
        rendered = f"modules:\n  edgeHub:\n    server: {address}\n    token: {token}\n"
        body = re.sub(r"\{\{ lookup\('template'.*?\}\}", lambda _: rendered, script)
        return subprocess.run(["sh", "-c", body], capture_output=True, text=True, check=True).stdout.strip()

    assert provision("10.0.0.1", "first") == "written"
    (tmp_path / "edgecore.yaml").write_text("the full configuration edgecore writes back on start\n")
    assert provision("10.0.0.1", "second") == "unchanged"
    assert provision("10.0.0.2", "second") == "written"
    (tmp_path / "edgecore.yaml").unlink()
    assert provision("10.0.0.2", "second") == "written"


def test_no_edge_task_calls_a_program_the_openwrt_image_does_not_ship() -> None:
    for task in EDGE_NODE_TASKS:
        assert not re.search(r"\bstat -c\b", str(task.get("ansible.builtin.raw", ""))), task["name"]


def test_dnsmasq_is_left_alone_when_it_already_binds_to_the_management_networks(tmp_path: Path) -> None:
    name = "Bind dnsmasq only to the management networks"
    task = next(task for task in EDGE_NODE_TASKS if task["name"] == name)
    uci = tmp_path / "uci"
    uci.write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        '  "show network") printf "%s\\n" network.mgmt0=interface network.lan=interface '
        "network.mgmt06=interface ;;\n"
        '  "-q get") echo "mgmt0 mgmt06" ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    uci.chmod(0o755)
    result = subprocess.run(
        ["sh", "-c", task["ansible.builtin.raw"]],
        capture_output=True,
        text=True,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        check=True,
    )

    assert result.stdout.strip() == "unchanged"
