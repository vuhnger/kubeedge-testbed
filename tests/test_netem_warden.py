from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

WARDEN = Path(__file__).parents[1] / "images/openwrt/files/usr/local/bin/netem-warden"
NOW = 1000

STUBS = {
    "sed": f"echo {NOW}",
    "logger": "true",
    "jq": "echo 0",
    "tc": 'echo "$@" >> "$TC_LOG"',
    "sleep": "kill -TERM $PPID",
}


def run_warden(tmp_path: Path, deadline: str) -> str:
    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()
    for name, body in STUBS.items():
        stub = bin_directory / name
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)
    deadlines = tmp_path / "netem"
    deadlines.mkdir()
    (deadlines / "eth1.deadline").write_text(deadline)
    tc_log = tmp_path / "tc.log"
    tc_log.touch()
    subprocess.run(
        ["/bin/sh", str(WARDEN)],
        env={
            "PATH": f"{bin_directory}:/usr/bin:/bin",
            "NETEM_DEADLINE_DIRECTORY": str(deadlines),
            "TC_LOG": str(tc_log),
        },
        timeout=10,
        check=False,
    )
    return tc_log.read_text()


@pytest.mark.parametrize("deadline", [str(NOW - 1), str(NOW + 601), "garbage", ""])
def test_restores_expired_or_untrusted_deadlines(tmp_path: Path, deadline: str) -> None:
    assert run_warden(tmp_path, deadline) == "qdisc del dev eth1 root\n"


def test_keeps_a_running_hold(tmp_path: Path) -> None:
    assert run_warden(tmp_path, str(NOW + 30)) == ""
