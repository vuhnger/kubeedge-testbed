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


@pytest.mark.parametrize(
    ("deadline", "restored"),
    [(str(NOW - 1), True), (str(NOW + 601), True), ("garbage", True), ("", True), (str(NOW + 30), False)],
)
def test_the_warden_restores_expired_or_untrusted_deadlines_and_keeps_a_running_hold(
    tmp_path: Path, deadline: str, restored: bool
) -> None:
    (tmp_path / "bin").mkdir()
    (tmp_path / "netem").mkdir()
    for name, body in STUBS.items():
        (tmp_path / "bin" / name).write_text(f"#!/bin/sh\n{body}\n")
        (tmp_path / "bin" / name).chmod(0o755)
    (tmp_path / "netem/eth1.deadline").write_text(deadline)
    (tmp_path / "tc.log").touch()
    env = {"PATH": f"{tmp_path}/bin:/usr/bin:/bin", "NETEM_DEADLINE_DIRECTORY": f"{tmp_path}/netem"}

    subprocess.run(
        ["/bin/sh", str(WARDEN)], env={**env, "TC_LOG": f"{tmp_path}/tc.log"}, timeout=10, check=False
    )

    assert (tmp_path / "tc.log").read_text() == ("qdisc del dev eth1 root\n" if restored else "")
