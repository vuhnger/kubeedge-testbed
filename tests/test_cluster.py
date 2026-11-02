from __future__ import annotations

import base64
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from conftest import ADDRESSES, SERVERS, TOPOLOGY
from testbed.__main__ import main
from testbed.cluster import (
    CommandFailed,
    netem_apply,
    netem_clear,
    netem_window,
    read_snapshot,
    spool_mark,
    spool_samples,
)
from testbed.config import ansible_inventory
from testbed.preflight import Host

ROOT = Path(__file__).resolve().parents[1]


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


def test_the_jump_host_itself_is_reached_without_jumping(shell, unit_cluster) -> None:
    issued = shell()

    unit_cluster.ssh("cloud", "true")
    unit_cluster.ssh("edge-1", "true")

    assert not any("ProxyJump" in option for option in issued.calls[0][0])
    assert "ProxyJump=debian@10.0.0.1" in issued.calls[1][0]


def cutting_the_node_off(command: str) -> str:
    raise CommandFailed("ssh lost the connection", exit_code=255)


def test_a_partition_is_confirmed_by_the_node_going_silent(shell, clock, unit_cluster) -> None:
    issued = shell(cutting_the_node_off)

    netem_apply(unit_cluster, "edge-1", 30)

    assert issued.commands == ["/usr/local/bin/netem-hold eth0 30 loss 100%", "true"]
    assert "ControlMaster=no" in issued.calls[1][0]
    assert issued.calls[1][1] < 15


def test_a_partition_the_node_still_answers_through_is_refused(shell, clock, unit_cluster) -> None:
    shell()

    with pytest.raises(CommandFailed, match="still answers management traffic"):
        netem_apply(unit_cluster, "edge-1", 30)


def test_a_node_that_refuses_the_impairment_is_not_mistaken_for_a_partition(
    shell, clock, unit_cluster
) -> None:
    def refusing(command: str) -> str:
        raise CommandFailed("netem-hold: not found", exit_code=127)

    shell(refusing)

    with pytest.raises(CommandFailed, match="not found"):
        netem_apply(unit_cluster, "edge-1", 30)


def test_the_window_is_read_from_the_stamps_the_node_wrote(shell, unit_cluster) -> None:
    shell(lambda command: "impaired 1787572801.25\nrestored 1787572806.75\n")

    impaired_at, restored_at = netem_window(unit_cluster, "edge-1")

    assert impaired_at == datetime(2026, 8, 24, 12, 0, 1, 250000, tzinfo=UTC)
    assert (restored_at - impaired_at).total_seconds() == 5.5


@pytest.mark.parametrize(
    ("stamps", "message"),
    [
        ("impaired 1787572801.25\n", "'restored'"),
        ("impaired \nrestored 1787572806.75\n", "unreadable window stamp 'impaired '"),
    ],
)
def test_a_window_the_node_never_closed_or_stamped_badly_fails_the_cycle(
    shell, clock, unit_cluster, stamps: str, message: str
) -> None:
    shell(lambda command: stamps)

    with pytest.raises(CommandFailed, match=message):
        netem_window(unit_cluster, "edge-1")


def test_lifting_the_impairment_stamps_the_window_only_when_netem_was_still_there(
    shell, clock, unit_cluster
) -> None:
    issued = shell()

    netem_clear(unit_cluster, "edge-1")

    assert issued.commands == [
        "if tc qdisc del dev eth0 root 2>/dev/null; then printf 'restored %s\\n' \"$(jq -n now)\" "
        ">> /srv/testbed/netem/eth0.window; fi; true"
    ]


def test_marking_empties_the_spool_and_only_the_bytes_after_the_mark_are_copied(shell, unit_cluster) -> None:
    issued = shell(
        lambda command: (
            "37\n"
            if command.startswith("[ ! -f ")
            else "4096\n"
            if command.startswith("wc -c")
            else "a sample\n"
        )
    )

    marks = spool_mark(unit_cluster, ("edge-1",), "/srv/testbed/metrics.ndjson")
    samples = spool_samples(unit_cluster, "edge-1", "/srv/testbed/metrics.ndjson", marks["edge-1"])

    assert ": > /srv/testbed/metrics.ndjson" in issued.commands[0]
    assert marks == {"edge-1": 37}
    assert issued.commands[-1].startswith("tail -c +38 ")
    assert samples == "a sample\n"


def test_a_spool_the_cap_emptied_during_the_run_fails_the_run(shell, unit_cluster) -> None:
    shell(lambda command: "12\n")

    with pytest.raises(CommandFailed, match="held 5000 when the run started"):
        spool_samples(unit_cluster, "edge-1", "/srv/testbed/metrics.ndjson", 5000)


def test_a_host_is_read_from_one_ssh_and_a_failure_stays_an_ssh_failure(
    shell, monkeypatch, unit_cluster
) -> None:
    monkeypatch.setattr("time.time", lambda: 1000.0)

    def answer(command: str) -> str:
        if command.startswith("jq"):
            return "1003.5\n2048\nnetem\n1\n0\n"
        if command.startswith("date"):
            return "999.0\n"
        return json.dumps({"items": []})

    shell(answer)
    hosts = read_snapshot(unit_cluster).hosts

    assert hosts["edge-1"] == Host(
        clock_offset=3.5, free_bytes=2097152, qdisc="netem", warden=True, agent=False
    )
    assert hosts["cloud"] == Host(clock_offset=1.0)

    def silent(command: str) -> str:
        if command.startswith("jq"):
            raise CommandFailed("no route to host", exit_code=255)
        return json.dumps({"items": []}) if "get " in command else "999.0\n"

    shell(silent)
    assert "no route to host" in read_snapshot(unit_cluster).hosts["edge-1"].error

    shell(lambda command: json.dumps({"items": []}) if "get " in command else "not a number\n")
    assert "unreadable answer" in read_snapshot(unit_cluster).hosts["edge-1"].error
