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
        restore = self._clear_command(interface)
        scheduled = shlex.quote(f"sleep {restore_after_seconds}; {restore}")
        return f"{impair} && (setsid sh -c {scheduled} >/dev/null 2>&1 &) && echo impaired"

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

        argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
        if self.jump_host:
            argv += ["-o", f"ProxyJump={self.jump_host}"]
        argv += [f"{user}@{address}", command]

        run_command(argv, COMMAND_TIMEOUT_SECONDS)


@dataclass(frozen=True)
class KubectlMgenDriver:
    namespace: str
    sender_selector: str
    receiver_selector: str
    target_service: str
    kubeconfig: str

    def start(self, script_name: str, duration_seconds: int) -> None:
        sender = self._pod_named_by(self.sender_selector)
        command = (
            f"mgen input /etc/mgen/{script_name} "
            f"output /var/log/mgen/sender.log flush txlog "
            f"stop {duration_seconds}"
        )
        self._exec(sender, f"MGEN_TARGET={self.target_service} nohup sh -c {shlex.quote(command)} &")

    def stop(self) -> None:
        sender = self._pod_named_by(self.sender_selector)
        self._exec(sender, "pkill mgen || true")

    def collect_logs(self, destination_directory: str) -> list[str]:
        Path(destination_directory).mkdir(parents=True, exist_ok=True)

        collected: list[str] = []
        for selector, filename in (
            (self.sender_selector, "sender.log"),
            (self.receiver_selector, "receiver.log"),
        ):
            pod = self._pod_named_by(selector)
            destination = str(Path(destination_directory) / f"{pod}-{filename}")
            run_command(
                self._kubectl(["cp", f"{self.namespace}/{pod}:/var/log/mgen/{filename}", destination]),
                LOG_COPY_TIMEOUT_SECONDS,
            )
            collected.append(destination)
        return collected

    def _pod_named_by(self, selector: str) -> str:
        output = run_command(
            self._kubectl(
                [
                    "get",
                    "pods",
                    "--namespace",
                    self.namespace,
                    "--selector",
                    selector,
                    "--field-selector",
                    "status.phase=Running",
                    "--output",
                    "jsonpath={.items[0].metadata.name}",
                ]
            ),
            COMMAND_TIMEOUT_SECONDS,
        ).strip()

        if not output:
            raise CommandFailed(f"no running pod matches selector '{selector}' in {self.namespace}")
        return output

    def _exec(self, pod: str, command: str) -> None:
        run_command(
            self._kubectl(["exec", "--namespace", self.namespace, pod, "--", "sh", "-c", command]),
            COMMAND_TIMEOUT_SECONDS,
        )

    def _kubectl(self, arguments: list[str]) -> list[str]:
        return ["kubectl", "--kubeconfig", self.kubeconfig, *arguments]


@dataclass(frozen=True)
class SpooledMgenDriver:
    ssh_user_by_node: dict[str, str]
    address_by_node: dict[str, str]
    sender_node: str
    receiver_node: str
    spool_directory: str = "/var/lib/testbed/mgen"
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

        argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
        if self.jump_host:
            argv += ["-o", f"ProxyJump={self.jump_host}"]
        argv += [f"{user}@{address}", command]

        return run_command(argv, timeout_seconds)
