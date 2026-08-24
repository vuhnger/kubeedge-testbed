from __future__ import annotations

import logging
import shlex
import subprocess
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

    def apply(self, node_name: str, interface: str, impairment: Impairment) -> None:
        self._remote(node_name, self._replace_qdisc_command(interface, impairment))

    def clear(self, node_name: str, interface: str) -> None:
        self._remote(node_name, f"tc qdisc del dev {interface} root || true")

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

        run_command(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=10",
                f"{user}@{address}",
                command,
            ],
            COMMAND_TIMEOUT_SECONDS,
        )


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
