from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment
from testbed.__main__ import main
from testbed.arms import ARM_SHAPES
from testbed.cluster import cloud_config, flux_documents
from testbed.topology import (
    addresses_from_servers,
    ansible_inventory,
    read_addresses,
    read_topology,
    read_versions,
)

ROOT = Path(__file__).resolve().parents[1]
ROLE = "testbed.thesis.uio.no/traffic-role"


def load(relative: str):
    return yaml.safe_load((ROOT / relative).read_text())


def container(relative: str) -> dict:
    return load(relative)["spec"]["template"]["spec"]["containers"][0]


EDGE_TASKS = load("infra/ansible/roles/edge_node/tasks/main.yaml")
CLOUD = {"role": "cloud", "flavor": "c1.large"}
EDGE = {"role": "edge", "flavor": "c1.medium"}
TOPOLOGY = {
    "key_pair": "test",
    "availability_zone": "unit",
    "network": "dualStack",
    "nodes": {"unit-cloud-1": CLOUD, "unit-edge-1": EDGE},
}
SERVERS = [
    {
        "Name": "unit-edge-1",
        "Networks": {"dualStack": ["158.37.66.204", "2001:700:2:8200::2412"]},
    },
    {
        "Name": "unit-cloud-1",
        "Networks": {"dualStack": ["2001:700:2:8200::25f1", "158.39.48.141"]},
    },
    {"Name": "someone-else", "Networks": {"dualStack": ["158.39.48.1"]}},
]
ADDRESSES = {"unit-edge-1": "158.37.66.204", "unit-cloud-1": "158.39.48.141"}


def repository(tmp_path: Path, **changes) -> Path:
    (tmp_path / "topology.yaml").write_text(yaml.safe_dump({**TOPOLOGY, **changes}))
    return tmp_path


def test_the_committed_topology_is_valid_and_the_edge_image_matches_the_openwrt_release() -> None:
    assert read_topology(ROOT)["nodes"]
    versions = load("versions.yaml")
    openwrt = versions["openwrt"]
    prefix = f"openwrt-{openwrt['release']}-{openwrt['target'].replace('/', '-')}-"
    assert versions["vm_images"]["edge"].startswith(prefix), "publish a new image, update versions.yaml"


@pytest.mark.parametrize(
    ("nodes", "message"),
    [
        ({"unit-cloud-1": CLOUD}, "role 'edge'"),
        ({"unit-edge-1": EDGE}, "exactly one node with role 'cloud'"),
        ({"unit-cloud-1": CLOUD, "unit-cloud-2": CLOUD, "unit-edge-1": EDGE}, "exactly one node"),
        ({"unit-cloud-1": CLOUD, "unit-edge-1": {"role": "edge"}}, "missing a flavor"),
        ({"unit-cloud-1": CLOUD, "unit-edge-1": EDGE, "unit-fog-1": {"role": "fog"}}, "unknown role"),
        ({"unit-cloud-1": CLOUD, "unit-edge-1": {**EDGE, "traffic": "sender"}}, "counterpart"),
    ],
)
def test_an_invalid_topology_is_rejected(tmp_path: Path, nodes: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        read_topology(repository(tmp_path, nodes=nodes))


def test_addresses_are_the_ipv4_entry_whichever_order_openstack_lists_them() -> None:
    assert addresses_from_servers(SERVERS, TOPOLOGY) == ADDRESSES


@pytest.mark.parametrize(
    ("servers", "message"),
    [
        (SERVERS[:1], "no server named .*unit-cloud-1"),
        ([*SERVERS, SERVERS[0]], "more than once"),
        ([SERVERS[0], {"Name": "unit-cloud-1", "Networks": {}}], "no IPv4 address"),
    ],
)
def test_addresses_refuse_a_listing_that_does_not_match_the_topology(servers, message) -> None:
    with pytest.raises(ValueError, match=message):
        addresses_from_servers(servers, TOPOLOGY)


@pytest.mark.parametrize("written", [None, "all:\n  hosts: {}\n"])
def test_a_missing_or_old_addresses_file_says_what_to_run(tmp_path: Path, written: str | None) -> None:
    if written:
        path = tmp_path / "infra/ansible/inventory/exp.addresses.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(written)

    with pytest.raises(ValueError, match="testbed addresses"):
        read_addresses(tmp_path, TOPOLOGY)


def test_the_inventory_gives_each_node_its_address_user_and_labels_and_jumps_through_the_cloud_node() -> None:
    nodes = {"unit-cloud-1": CLOUD, "unit-edge-1": {**EDGE, "traffic": "sender"}}
    groups = ansible_inventory({**TOPOLOGY, "nodes": nodes}, ADDRESSES)["all"]["children"]

    assert groups["cloud"]["hosts"]["unit-cloud-1"] == {
        "ansible_host": "158.39.48.141",
        "ansible_user": "debian",
        "testbed_labels": {"testbed.thesis.uio.no/role": "cloud"},
    }
    assert groups["edge"]["hosts"]["unit-edge-1"] == {
        "ansible_host": "158.37.66.204",
        "ansible_user": "root",
        "testbed_labels": {"testbed.thesis.uio.no/role": "edge", ROLE: "sender"},
    }
    assert "ProxyJump=debian@158.39.48.141" in groups["edge"]["vars"]["ansible_ssh_common_args"]


def test_versions_survive_the_eval_in_the_image_scripts(monkeypatch, capsys) -> None:
    monkeypatch.chdir(ROOT)

    assert main(["versions"]) == 0
    script = f'{capsys.readouterr().out}\nprintf %s "$VM_IMAGES_CLOUD"'
    printed = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout

    assert printed == load("versions.yaml")["vm_images"]["cloud"]


PUBLIC_KEY = "ssh-ed25519 AAAAtestkey flux"


def install_tool(directory: Path, name: str, body: str = "") -> None:
    path = directory / name
    path.write_text(f'#!/bin/sh\nprintf "%s\\n" "{name}: $*" >> "$CALLS"\n{body}\n')
    path.chmod(0o755)


@pytest.fixture
def tools(tmp_path: Path, monkeypatch) -> Path:
    directory = tmp_path / "bin"
    directory.mkdir()
    install_tool(directory, "terraform")
    install_tool(directory, "ssh-keygen")
    install_tool(directory, "git", 'case "$3" in rev-parse) echo abc123 ;; branch) echo origin/main ;; esac')
    (tmp_path / "servers.json").write_text(json.dumps(SERVERS))
    install_tool(directory, "openstack", f"cat {tmp_path / 'servers.json'}")
    install_tool(directory, "ansible-playbook", f'cp "$3" {tmp_path / "inventory.json"}')
    encoded = base64.b64encode(PUBLIC_KEY.encode()).decode()
    install_tool(directory, "ssh", f'case "$*" in *identity*) echo {encoded} ;; esac')
    install_tool(
        directory,
        "gh",
        'case "$3" in list) echo "[]" ;; add) cat > ' + str(tmp_path / "deploy-key") + " ;; esac",
    )
    (tmp_path / "infra/ansible").mkdir(parents=True)
    (tmp_path / "stacks/edgemesh").mkdir(parents=True)
    (tmp_path / "topology.yaml").write_text(yaml.safe_dump(TOPOLOGY))
    for name in ("flux.yaml", "versions.yaml"):
        shutil.copy(ROOT / name, tmp_path / name)
    monkeypatch.setenv("PATH", f"{directory}:/usr/bin:/bin")
    monkeypatch.setenv("CALLS", str(tmp_path / "calls"))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def calls(tools: Path) -> str:
    return (tools / "calls").read_text()


def test_up_deploys_the_platform_between_the_cloud_play_and_the_edge_play(tools) -> None:
    assert main(["up"]) == 0

    log = calls(tools)
    ordered = [
        "terraform: -chdir=infra/terraform apply",
        "openstack: --os-cloud nrec server list",
        "--limit cloud",
        "flux install --version=",
        "flux create secret git flux-system --url=ssh://git@github.com/vuhnger/kubeedge-testbed",
        "gh: repo deploy-key add - --repo vuhnger/kubeedge-testbed",
        "kubectl apply -f -",
        "--limit edge",
    ]
    assert [log.index(step) for step in ordered] == sorted(log.index(step) for step in ordered)
    assert yaml.safe_load((tools / "infra/ansible/inventory/exp.addresses.yaml").read_text()) == ADDRESSES
    assert json.loads((tools / "inventory.json").read_text()) == ansible_inventory(TOPOLOGY, ADDRESSES)
    assert (tools / "deploy-key").read_text() == PUBLIC_KEY
    assert "ref:\n    commit: abc123" in log


def test_up_keeps_the_credentials_flux_already_has(tools) -> None:
    assert main(["up"]) == 0

    assert "get secret flux-system > /dev/null 2>&1 || sudo env" in calls(tools)


def test_up_does_not_add_a_deploy_key_github_already_has(tools) -> None:
    install_tool(tools / "bin", "gh", """echo '[{"key": "ssh-ed25519 AAAAtestkey"}]'""")

    assert main(["up"]) == 0

    assert "deploy-key add" not in calls(tools)


def test_up_stops_before_ansible_when_terraform_fails(tools, capsys) -> None:
    install_tool(tools / "bin", "terraform", "exit 1")

    assert main(["up"]) == 1
    assert "failed" in capsys.readouterr().err
    assert "ansible-playbook" not in calls(tools)


def test_up_reports_a_failed_flux_install_instead_of_a_traceback(tools, capsys) -> None:
    install_tool(tools / "bin", "ssh", "echo refused >&2; exit 1")

    assert main(["up"]) == 1
    assert "refused" in capsys.readouterr().err
    assert "--limit edge" not in calls(tools)


def test_up_refuses_a_commit_flux_cannot_fetch_before_it_creates_anything(tools, capsys) -> None:
    install_tool(tools / "bin", "git", 'case "$3" in rev-parse) echo abc123 ;; esac')

    assert main(["up"]) == 1
    assert "not pushed" in capsys.readouterr().err
    assert "terraform" not in calls(tools)


def test_up_names_the_tool_that_is_missing(tools, capsys, monkeypatch) -> None:
    monkeypatch.setattr("testbed.__main__.REQUIRED_TOOLS", ("terraform", "not-installed"))

    assert main(["up"]) == 1
    assert "not-installed" in capsys.readouterr().err
    assert not (tools / "calls").exists()


@pytest.mark.parametrize("stack", ARM_SHAPES)
def test_flux_deploys_the_stack_at_the_commit_with_the_pinned_versions(stack: str) -> None:
    versions = read_versions(ROOT)
    source, platform, workloads = flux_documents(ROOT, versions, stack, "abc123")

    assert source["spec"]["ref"] == {"commit": "abc123"}
    for document, name in ((platform, "platform"), (workloads, "workloads")):
        assert document["spec"]["path"] == f"./stacks/{stack}/{name}"
        assert (ROOT / document["spec"]["path"] / "kustomization.yaml").exists()
    assert platform["spec"]["postBuild"]["substitute"]["EDGEMESH_VERSION"] == versions["edgemesh"]["version"]


def test_flux_refuses_a_stack_that_does_not_exist() -> None:
    with pytest.raises(ValueError, match="stacks/mesh-less"):
        flux_documents(ROOT, read_versions(ROOT), "mesh-less", "abc123")


@pytest.mark.parametrize(("stack", "shape"), ARM_SHAPES.items(), ids=list(ARM_SHAPES))
def test_a_stack_deploys_the_shape_the_run_expects(stack: str, shape) -> None:
    platform = load(f"stacks/{stack}/platform/kustomization.yaml")["resources"]
    workloads = (ROOT / f"stacks/{stack}/workloads/kustomization.yaml").read_text()

    assert ("../../../platform/edgemesh.yaml" in platform) is shape.edgemesh_deployed
    assert ("169.254.96.16" in workloads) is shape.edgemesh_deployed
    assert ("/spec/template/spec/hostNetwork" in workloads) is shape.traffic_on_host_network


def platform_documents() -> list[dict]:
    return [
        document
        for path in sorted((ROOT / "platform").glob("*.yaml"))
        for document in yaml.safe_load_all(path.read_text())
    ]


def test_every_version_a_platform_manifest_asks_for_is_substituted() -> None:
    _, platform, _ = flux_documents(ROOT, read_versions(ROOT), "edgemesh", "abc123")
    asked = {
        name
        for path in (ROOT / "platform").glob("*.yaml")
        for name in re.findall(r"\$\{(\w+)\}", path.read_text())
    }

    assert asked == set(platform["spec"]["postBuild"]["substitute"])


def test_helm_releases_read_only_what_the_cloud_config_provides() -> None:
    _, config_map = cloud_config(TOPOLOGY, ADDRESSES)
    references = [
        reference
        for document in platform_documents()
        if document["kind"] == "HelmRelease"
        for reference in document["spec"]["valuesFrom"]
    ]

    assert config_map["data"] == {"name": "unit-cloud-1", "address": "158.39.48.141"}
    assert len(references) == 3
    for reference in references:
        assert reference["name"] == config_map["metadata"]["name"]
        assert reference["valuesKey"] in config_map["data"]


def test_every_workload_image_is_pinned_by_flux() -> None:
    _, _, workloads = flux_documents(ROOT, read_versions(ROOT), "edgemesh", "abc123")
    pinned = {image["name"] for image in workloads["spec"]["images"]}
    used = set(
        re.findall(r"image: (\S+)", "".join(p.read_text() for p in (ROOT / "workloads").glob("*.yaml")))
    )

    assert used == pinned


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
        user = container(f"workloads/{name}.yaml")["securityContext"]["runAsUser"]
        assert f"chown {user}:{user}" in owner, name


def spool_path(constant: str) -> Path:
    source = (ROOT / "workloads/service-probe/main.go").read_text()
    return Path(re.search(rf'\b{constant}\s*=\s*"([^"]+)"', source).group(1))


def test_the_root_state_sampler_has_a_spool_file_it_can_append_to_with_every_capability_dropped() -> None:
    security = container("workloads/state.yaml")["securityContext"]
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


@pytest.mark.parametrize("path", sorted((ROOT / "workloads").glob("mgen-*.yaml")), ids=lambda p: p.stem)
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
