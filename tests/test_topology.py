from __future__ import annotations

import copy
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment
from testbed.__main__ import main
from testbed.topology import render

ROOT = Path(__file__).resolve().parents[1]
TOPOLOGY_FILES = sorted((ROOT / "topology").glob("*.yaml"))
ROLE = "testbed.thesis.uio.no/traffic-role"


def load(relative: str):
    return yaml.safe_load((ROOT / relative).read_text())


def container(relative: str) -> dict:
    return load(relative)["spec"]["template"]["spec"]["containers"][0]


EDGE_TASKS = load("infra/ansible/roles/edge_node/tasks/main.yaml")
MINIMAL = {
    "environment": "unit",
    "provider": "physical",
    "ssh": {"key_pair": "test", "user_by_os": {"openwrt": "root", "debian": "debian"}},
    "nodes": [
        {"name": "unit-cloud-1", "role": "cloud", "os": "debian", "placement": {"address": "10.0.0.1"}},
        {"name": "unit-edge-1", "role": "edge", "os": "openwrt", "placement": {"address": "10.0.0.2"}},
    ],
}


def rendered(tmp_path: Path, **changes) -> dict[str, str]:
    path = tmp_path / "unit.yaml"
    path.write_text(yaml.safe_dump({**copy.deepcopy(MINIMAL), **changes}))
    return render(path)[0]


def clustered(tmp_path: Path, arm: str) -> dict[str, str]:
    return rendered(tmp_path, cluster={"advertise_address": "10.0.0.1", "arm": arm})


@pytest.mark.parametrize("path", TOPOLOGY_FILES, ids=lambda path: path.stem)
def test_every_committed_topology_renders_to_files_on_disk(path: Path) -> None:
    for relative, content in render(path.relative_to(ROOT))[0].items():
        assert (ROOT / relative).read_text() == content, f"{relative} is stale; run 'uv run testbed generate'"


def test_check_fails_on_a_stale_or_leftover_generated_file_and_generate_repairs_both(
    tmp_path, monkeypatch
) -> None:
    (tmp_path / "topology").mkdir()
    cluster = {"advertise_address": "10.0.0.1", "arm": "edgemesh"}
    (tmp_path / "topology/unit.yaml").write_text(yaml.safe_dump({**MINIMAL, "cluster": cluster}))
    monkeypatch.chdir(tmp_path)
    inventory = tmp_path / "infra/ansible/inventory/unit.static.yaml"
    leftover = tmp_path / "workloads/overlays/unit/generated/traffic-network.yaml"

    assert main(["check"]) == 1
    assert main(["generate"]) == 0 and main(["check"]) == 0
    assert not (tmp_path / "infra/terraform").exists()
    inventory.write_text("edited by hand\n")
    leftover.write_text("left over from the direct arm\n")
    assert main(["check"]) == 1
    assert main(["generate"]) == 0
    assert main(["check"]) == 0 and not leftover.exists()


CLOUD, EDGE = MINIMAL["nodes"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"nodes": [CLOUD, EDGE, EDGE]}, "appears twice"),
        ({"nodes": [CLOUD]}, "role 'edge'"),
        ({"nodes": [CLOUD, EDGE, {**CLOUD, "name": "unit-cloud-2"}]}, "exactly one node with role 'cloud'"),
        ({"nodes": [CLOUD, {**EDGE, "placement": {}}]}, r"placement\.address"),
        ({"provider": "openstack"}, r"placement\.flavor"),
        ({"ssh": {"user_by_os": {"debian": "debian"}}}, "no ssh user configured"),
        ({"nodes": [CLOUD, {**EDGE, "labels": {ROLE: "sender"}}]}, "counterpart"),
        ({"cluster": {"advertise_address": "10.0.0.1", "arm": "mesh-less"}}, r"cluster\.arm 'mesh-less'"),
        ({"cluster": {"edge_node_limit": 10}}, "advertise_address"),
    ],
)
def test_an_invalid_topology_is_rejected(tmp_path: Path, changes: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        rendered(tmp_path, **changes)


def test_every_node_gets_its_role_as_a_label_next_to_the_labels_it_declares(tmp_path: Path) -> None:
    files = rendered(
        tmp_path,
        nodes=[
            CLOUD,
            {**EDGE, "labels": {ROLE: "sender"}},
            {**EDGE, "name": "unit-edge-2", "labels": {ROLE: "receiver"}},
        ],
    )
    groups = yaml.safe_load(files["infra/ansible/inventory/unit.static.yaml"])["all"]["children"]

    assert groups["cloud"]["hosts"]["unit-cloud-1"]["testbed_labels"] == {
        "testbed.thesis.uio.no/role": "cloud"
    }
    assert groups["edge"]["hosts"]["unit-edge-1"]["testbed_labels"] == {
        "testbed.thesis.uio.no/role": "edge",
        ROLE: "sender",
    }


def test_the_arm_decides_which_edgemesh_and_host_network_files_are_rendered(tmp_path: Path) -> None:
    platform_less = clustered(tmp_path, "platform-less")
    kustomization = "workloads/overlays/unit/generated/kustomization.yaml"
    platform = yaml.safe_load(platform_less["platform/overlays/unit/kustomization.yaml"])

    assert "platform/overlays/unit/edgemesh-values.yaml" not in platform_less
    assert all("edgemesh" not in resource for resource in platform["resources"])
    assert "components" not in yaml.safe_load(platform_less[kustomization])

    direct = clustered(tmp_path, "direct")
    patch = yaml.safe_load(direct["workloads/overlays/unit/generated/traffic-network.yaml"])
    selector = yaml.safe_load(direct[kustomization])["patches"][0]["target"]["labelSelector"]

    assert selector == "testbed.thesis.uio.no/traffic-endpoint=mgen"
    assert {"op": "add", "path": "/spec/template/spec/hostNetwork", "value": True} in patch
    assert "platform/overlays/unit/edgemesh-values.yaml" in direct


@pytest.mark.parametrize("path", TOPOLOGY_FILES, ids=lambda path: path.stem)
def test_a_committed_topology_has_its_overlays_a_relay_node_and_an_image_for_every_variant(path) -> None:
    topology = yaml.safe_load(path.read_text())
    environment, cluster = topology["environment"], topology.get("cluster")
    openwrt = load("versions.yaml")["openwrt"]
    build_script = (ROOT / "images/openwrt/build.sh").read_text()
    if cluster:
        for template in ("clusters/{}", "platform/overlays/{}", "workloads/overlays/{}"):
            assert (ROOT / template.format(environment) / "kustomization.yaml").exists()
        meshed = cluster.get("arm", "edgemesh") != "platform-less"
        if meshed:
            files = render(path.relative_to(ROOT))[0]
            values = yaml.safe_load(files[f"platform/overlays/{environment}/edgemesh-values.yaml"])
            assert values["spec"]["values"]["agent"]["relayNodes"][0]["advertiseAddress"]
        if (ROOT / "workloads/overlays" / environment / "smoke").exists():
            assert meshed, "the smoke job dials the receiver through EdgeMesh"
    if topology["provider"] == "openstack":
        prefix = f"openwrt-{openwrt['release']}-{openwrt['target'].replace('/', '-')}-"
        assert topology["openstack"]["edge_image"].startswith(prefix), (
            "publish a new image, update the topology"
        )
    for entry in topology["nodes"]:
        variant = entry["placement"].get("image_variant")
        assert variant is None or f"  {variant})" in build_script, f"build.sh cannot build '{variant}'"
        if topology["provider"] == "physical" and entry["os"] == "openwrt":
            assert variant, f"{entry['name']} declares no placement.image_variant"


@pytest.mark.parametrize(
    "path", sorted((ROOT / "workloads").rglob("*.yaml")), ids=lambda p: str(p.relative_to(ROOT))
)
def test_workloads_that_schedule_on_edge_nodes_are_labelled_for_edge_dns(path: Path) -> None:
    for document in filter(None, yaml.safe_load_all(path.read_text())):
        spec = ((document.get("spec") or {}).get("template") or {}).get("spec") or {}
        selector = spec.get("nodeSelector") or {}
        if (selector.get("testbed.thesis.uio.no/role") == "edge" or ROLE in selector) and spec.get(
            "dnsPolicy"
        ) != "Default":
            labels = document["metadata"].get("labels") or {}
            assert labels.get("testbed.thesis.uio.no/schedules-on") == "edge", document["metadata"]["name"]


def edge_script(name_part: str) -> str:
    return next(task for task in EDGE_TASKS if name_part in task["name"])["ansible.builtin.raw"]


def test_the_collector_and_the_probe_run_as_the_user_that_owns_the_spool() -> None:
    owner = edge_script("do not run as root write their spools")
    for name in ("collect", "probe"):
        user = container(f"workloads/base/service-probe/{name}.yaml")["securityContext"]["runAsUser"]
        assert f"chown {user}:{user}" in owner, name


def spool_path(constant: str) -> Path:
    source = (ROOT / "workloads/service-probe/main.go").read_text()
    return Path(re.search(rf'\b{constant}\s*=\s*"([^"]+)"', source).group(1))


def test_the_root_state_sampler_has_a_spool_file_it_can_append_to_with_every_capability_dropped() -> None:
    security = container("workloads/base/service-probe/state.yaml")["securityContext"]
    path = spool_path("stateSpoolPath")

    assert security["runAsUser"] == 0 and security["readOnlyRootFilesystem"] is True
    assert "ALL" in security["capabilities"]["drop"]
    assert f"touch {path} && chown 0:0 {path}" in edge_script("run as root a spool file"), (
        "root cannot create it without DAC_OVERRIDE"
    )


def test_the_role_caps_every_spool_that_a_sampler_appends_to() -> None:
    capped = edge_script("Empty a spool that outgrows")

    assert "/srv/testbed/*.ndjson" in capped and "209715200" in capped
    assert '[ "$(readlink /proc/$$/fd/3)" != "$spool" ] ||' in capped, (
        "a planted symlink would empty any file"
    )
    assert ": > /proc/$$/fd/3" in capped
    assert '3< "$spool"' in capped, "opening for writing would create a dangling symlink target as root"
    for constant in ("collectSpoolPath", "stateSpoolPath"):
        path = spool_path(constant)
        assert str(path.parent) == "/srv/testbed" and path.suffix == ".ndjson"


@pytest.mark.parametrize("path", sorted((ROOT / "workloads/base/mgen").glob("*.yaml")), ids=lambda p: p.stem)
def test_every_traffic_deployment_carries_the_traffic_endpoint_label(path: Path) -> None:
    for document in yaml.safe_load_all(path.read_text()):
        if isinstance(document, dict) and document.get("kind") == "Deployment":
            labels = document["metadata"].get("labels") or {}
            assert labels.get("testbed.thesis.uio.no/traffic-endpoint") == "mgen"


@pytest.mark.parametrize(
    "task",
    [task for task in EDGE_TASKS if "'changed' in" in str(task.get("changed_when"))],
    ids=lambda task: task["name"],
)
def test_an_edge_task_that_reports_unchanged_is_not_counted_as_changed(task: dict) -> None:
    condition = Environment().compile_expression(task["changed_when"])

    assert not condition({task["register"]: {"stdout": "unchanged\r\n", "stdout_lines": ["unchanged"]}})
    assert condition({task["register"]: {"stdout": "changed\r\n", "stdout_lines": ["changed"]}})


def test_the_edgecore_configuration_is_left_alone_when_only_the_join_token_rotated(tmp_path: Path) -> None:
    task = next(task for task in EDGE_TASKS if task["name"] == "Write the edgecore configuration")
    script = task["ansible.builtin.raw"].replace("/etc/kubeedge/config", str(tmp_path))

    def provision(address: str, token: str) -> str:
        text = f"modules:\n  edgeHub:\n    server: {address}\n    token: {token}\n"
        body = re.sub(r"\{\{ lookup\('template'.*?\}\}", lambda _: text, script)
        return subprocess.run(["sh", "-c", body], capture_output=True, text=True, check=True).stdout.strip()

    assert provision("10.0.0.1", "first") == "written"
    (tmp_path / "edgecore.yaml").write_text("the full configuration edgecore writes back on start\n")
    assert provision("10.0.0.1", "second") == "unchanged"
    assert provision("10.0.0.2", "second") == "written"
    (tmp_path / "edgecore.yaml").unlink()
    assert provision("10.0.0.2", "second") == "written"


def test_dnsmasq_is_left_alone_when_it_already_binds_to_the_management_networks(tmp_path: Path) -> None:
    task = next(t for t in EDGE_TASKS if t["name"] == "Bind dnsmasq only to the management networks")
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
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin"}
    result = subprocess.run(
        ["sh", "-c", task["ansible.builtin.raw"]], capture_output=True, text=True, env=env, check=True
    )

    assert result.stdout.strip() == "unchanged"
