from __future__ import annotations

import logging
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .plan import Impairment

logger = logging.getLogger(__name__)

COMMAND_TIMEOUT_SECONDS = 60
SSH_OPTIONS = [
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "ControlMaster=no",
    "-o",
    "ControlPath=none",
]
LOG_COPY_TIMEOUT_SECONDS = 300


class CommandFailed(RuntimeError):
    pass


def run_command(argv: list[str], timeout_seconds: int) -> str:
    logger.debug("running %s", shlex.join(argv))
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise CommandFailed(f"{shlex.join(argv)} timed out after {timeout_seconds}s") from error

    if completed.returncode != 0:
        raise CommandFailed(
            f"{shlex.join(argv)} exited with {completed.returncode}: {completed.stderr.strip()}"
        )
    return completed.stdout


@dataclass(frozen=True)
class SshNetemDriver:
    ssh_user_by_node: dict[str, str]
    address_by_node: dict[str, str]
    jump_host: str | None = None
    reachability_timeout_seconds: int = 300

    def apply(
        self,
        node_name: str,
        interface: str,
        impairment: Impairment,
        restore_after_seconds: int,
    ) -> None:
        command = self._impair_then_restore(interface, impairment, restore_after_seconds)
        try:
            self._remote(node_name, command)
        except CommandFailed:
            if not impairment.is_full_partition:
                raise
            logger.info("lost management to %s while impairing it, which is the point", node_name)

        if impairment.is_full_partition:
            self._require_unreachable(node_name)

    def clear(self, node_name: str, interface: str) -> None:
        deadline = time.monotonic() + self.reachability_timeout_seconds
        while True:
            try:
                self._remote(node_name, self._clear_command(interface))
                return
            except CommandFailed:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(5)

    def _require_unreachable(self, node_name: str) -> None:
        try:
            self._remote(node_name, "true")
        except CommandFailed:
            return
        raise CommandFailed(
            f"{node_name} still answers management traffic after a full partition was applied, "
            "so the impairment did not take effect and the measurement would be meaningless"
        )

    def _impair_then_restore(self, interface: str, impairment: Impairment, restore_after_seconds: int) -> str:
        impair = self._replace_qdisc_command(interface, impairment)
        scheduled = shlex.quote(self._restore_at_a_deadline(interface, restore_after_seconds))
        return f"{impair} && (setsid nohup sh -c {scheduled} >/dev/null 2>&1 &) && echo impaired"

    def _restore_at_a_deadline(self, interface: str, restore_after_seconds: int) -> str:
        return (
            f"remaining={restore_after_seconds}; "
            'while [ "$remaining" -gt 0 ]; do sleep 1; remaining=$((remaining - 1)); done; '
            f"{self._clear_command(interface)}"
        )

    def _clear_command(self, interface: str) -> str:
        return f"tc qdisc del dev {interface} root 2>/dev/null || true"

    def _replace_qdisc_command(self, interface: str, impairment: Impairment) -> str:
        parts = ["tc", "qdisc", "replace", "dev", interface, "root", "netem"]
        if impairment.delay_ms > 0:
            parts += ["delay", f"{impairment.delay_ms}ms"]
            if impairment.jitter_ms > 0:
                parts += [f"{impairment.jitter_ms}ms"]
        if impairment.loss_percent > 0:
            parts += ["loss", f"{impairment.loss_percent}%"]
        return " ".join(parts)

    def _remote(self, node_name: str, command: str) -> None:
        try:
            user = self.ssh_user_by_node[node_name]
            address = self.address_by_node[node_name]
        except KeyError:
            raise CommandFailed(f"node '{node_name}' is not in the inventory") from None

        argv = ["ssh", *SSH_OPTIONS]
        if self.jump_host:
            argv += ["-o", f"ProxyJump={self.jump_host}"]
        argv += [f"{user}@{address}", command]

        run_command(argv, COMMAND_TIMEOUT_SECONDS)


@dataclass(frozen=True)
class SpooledMgenDriver:
    ssh_user_by_node: dict[str, str]
    address_by_node: dict[str, str]
    sender_node: str
    receiver_node: str
    spool_directory: str = "/srv/testbed/mgen"
    jump_host: str | None = None
    run_id: str = "run"

    def start(self, script_name: str, duration_seconds: int) -> None:
        request = f"{self.run_id}\n{script_name}\n{duration_seconds}\n"
        self._remote(
            self.sender_node,
            f"cat > {self._path('request')} <<'REQUEST'\n{request}REQUEST",
        )

    def stop(self) -> None:
        self._remote(self.sender_node, "pkill -x mgen 2>/dev/null || true")

    def collect_logs(self, destination_directory: str) -> list[str]:
        destination = Path(destination_directory)
        destination.mkdir(parents=True, exist_ok=True)

        collected: list[str] = []
        for node, filename in (
            (self.sender_node, f"{self.run_id}.log"),
            (self.receiver_node, "receiver.log"),
        ):
            local = destination / f"{node}-{filename}"
            local.write_text(self._read_remote_file(node, self._path(filename)))
            collected.append(str(local))
        return collected

    def _path(self, name: str) -> str:
        return f"{self.spool_directory}/{name}"

    def _read_remote_file(self, node_name: str, path: str) -> str:
        return self._remote(node_name, f"cat {shlex.quote(path)}", LOG_COPY_TIMEOUT_SECONDS)

    def _remote(self, node_name: str, command: str, timeout_seconds: int = COMMAND_TIMEOUT_SECONDS) -> str:
        try:
            user = self.ssh_user_by_node[node_name]
            address = self.address_by_node[node_name]
        except KeyError:
            raise CommandFailed(f"node '{node_name}' is not in the inventory") from None

        argv = ["ssh", *SSH_OPTIONS]
        if self.jump_host:
            argv += ["-o", f"ProxyJump={self.jump_host}"]
        argv += [f"{user}@{address}", command]

        return run_command(argv, timeout_seconds)
