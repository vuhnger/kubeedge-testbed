from __future__ import annotations

import logging
import shlex
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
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
MGEN_PROCESS_QUERY = "pgrep -x mgen"
MGEN_KILL_COMMAND = "killall mgen"

PROBE_SPOOL_DIRECTORY = "/srv/testbed/probe"
PROBE_REQUEST_FILE_NAME = "request"
PROBE_PROFILE = "constant"
CONVERGENCE_SPOOL_PATH = "/srv/testbed/convergence.ndjson"


SSH_TRANSPORT_FAILURE_EXIT_CODE = 255
PARTITION_WINDOW_EVENTS = frozenset({"impaired", "restored"})


class CommandFailed(RuntimeError):
    def __init__(self, message: str, exit_code: int | None = None) -> None:
        super().__init__(message)
        self.exit_code = exit_code

    @property
    def was_answered_by_the_node(self) -> bool:
        return self.exit_code not in (None, SSH_TRANSPORT_FAILURE_EXIT_CODE)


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
            f"{shlex.join(argv)} exited with {completed.returncode}: {completed.stderr.strip()}",
            exit_code=completed.returncode,
        )
    return completed.stdout


def _netem_arguments(impairment: Impairment) -> list[str]:
    arguments: list[str] = []
    if impairment.delay_ms > 0:
        arguments += ["delay", f"{impairment.delay_ms}ms"]
        if impairment.jitter_ms > 0:
            arguments += [f"{impairment.jitter_ms}ms"]
    if impairment.loss_percent > 0:
        arguments += ["loss", f"{impairment.loss_percent}%"]
    return arguments


@dataclass(frozen=True)
class RemoteShell:
    ssh_user_by_node: dict[str, str]
    address_by_node: dict[str, str]
    jump_host: str | None = None

    def read(self, node_name: str, command: str, timeout_seconds: int = COMMAND_TIMEOUT_SECONDS) -> str:
        try:
            user = self.ssh_user_by_node[node_name]
            address = self.address_by_node[node_name]
        except KeyError:
            raise CommandFailed(f"node '{node_name}' is not in the inventory") from None

        target = f"{user}@{address}"
        argv = ["ssh", *SSH_OPTIONS]
        if self.jump_host and self.jump_host != target:
            argv += ["-o", f"ProxyJump={self.jump_host}"]
        argv += [target, command]

        return run_command(argv, timeout_seconds)


class NoTrafficDriver:
    def start(self, script_name: str, duration_seconds: int) -> None:
        raise RuntimeError(
            f"an idle run has no traffic to start, yet the runner asked for {script_name} "
            f"over {duration_seconds}s"
        )

    def stop(self) -> None:
        return None

    def packets_sent(self) -> int:
        return 0

    def packets_received(self) -> int:
        return 0

    def collect_logs(self, destination_directory: str) -> list[str]:
        logger.info("no traffic was run, so nothing is collected into %s", destination_directory)
        return []


KUBECTL_TIMEOUT_SECONDS = 30
KUBECTL_ON_THE_CLOUD_NODE = "sudo k3s kubectl"


@dataclass(frozen=True)
class KubectlOnCloudNode:
    shell: RemoteShell
    cloud_node: str
    program: str = KUBECTL_ON_THE_CLOUD_NODE
    timeout_seconds: int = KUBECTL_TIMEOUT_SECONDS

    def read(self, arguments: str) -> str:
        return self.shell.read(self.cloud_node, f"{self.program} {arguments}", self.timeout_seconds)


# Driver for tc netem
@dataclass(frozen=True)
class SshNetemDriver:
    shell: RemoteShell
    reachability_timeout_seconds: int = 300
    settle_seconds: int = 1
    probe_timeout_seconds: int = 8
    schedule_timeout_seconds: int = 15
    partition_confirmation_seconds: int = 5
    hold_program: str = "/usr/local/bin/netem-hold"
    window_directory: str = "/srv/testbed/netem"
    window_timeout_seconds: int = 15

    def apply(
        self,
        node_name: str,
        interface: str,
        impairment: Impairment,
        restore_after_seconds: int,
    ) -> None:
        self._require_no_impairment_in_flight(node_name, interface)

        command = self._impair_and_schedule_restore(interface, impairment, restore_after_seconds)
        if not impairment.is_full_partition:
            self._read(node_name, command, self.schedule_timeout_seconds)
            logger.info("%s accepted the impairment and stayed reachable", node_name)
            return

        self._require_room_to_confirm_the_partition(restore_after_seconds)
        try:
            self._read(node_name, command, self.partition_confirmation_seconds)
            logger.info("%s still answered while a full partition was applied to it", node_name)
        except CommandFailed as error:
            if error.was_answered_by_the_node:
                raise
            logger.info("lost management to %s while impairing it, which is the point", node_name)

        self._require_unreachable(node_name)

    def _require_room_to_confirm_the_partition(self, restore_after_seconds: int) -> None:
        seconds_needed = (
            self.partition_confirmation_seconds + self.settle_seconds + self.probe_timeout_seconds
        )
        if restore_after_seconds > seconds_needed:
            return
        raise CommandFailed(
            f"a {restore_after_seconds}s partition leaves no room to confirm itself: confirming it "
            f"takes up to {seconds_needed}s, so the probe would land after the node on which the "
            "impairment expires had already recovered, and a recovered node looks exactly like an "
            "impairment that never took effect"
        )

    def _impair_and_schedule_restore(
        self, interface: str, impairment: Impairment, restore_after_seconds: int
    ) -> str:
        return " ".join(
            [self.hold_program, interface, str(restore_after_seconds), *_netem_arguments(impairment)]
        )

    def clear(self, node_name: str, interface: str) -> None:
        deadline = time.monotonic() + self.reachability_timeout_seconds
        while True:
            try:
                self._read(node_name, self._restore_and_stamp(interface))
                return
            except CommandFailed:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(5)

    def _restore_and_stamp(self, interface: str) -> str:
        return (
            f"if tc qdisc del dev {interface} root 2>/dev/null; then "
            f"printf 'restored %s\\n' \"$(jq -n now)\" >> {self._window_path(interface)}; fi; true"
        )

    def observed_window(self, node_name: str, interface: str) -> tuple[datetime, datetime]:
        deadline = time.monotonic() + self.window_timeout_seconds
        while True:
            stamps = self._window_stamps(node_name, interface)
            if stamps.keys() >= PARTITION_WINDOW_EVENTS:
                return stamps["impaired"], stamps["restored"]
            if time.monotonic() >= deadline:
                missing = sorted(PARTITION_WINDOW_EVENTS - stamps.keys())
                raise CommandFailed(
                    f"{node_name} has no {missing} stamp for {interface} after "
                    f"{self.window_timeout_seconds}s, and a partition is only measured when the "
                    "node stamped both when the impairment took effect and when it was lifted"
                )
            time.sleep(1)

    def _window_stamps(self, node_name: str, interface: str) -> dict[str, datetime]:
        listing = self._read(node_name, f"cat {self._window_path(interface)} 2>/dev/null || true")
        stamps: dict[str, datetime] = {}
        for line in listing.splitlines():
            event, _, epoch = line.partition(" ")
            try:
                stamps.setdefault(event, datetime.fromtimestamp(float(epoch), UTC))
            except ValueError as error:
                raise CommandFailed(f"{node_name} wrote an unreadable window stamp '{line}'") from error
        return stamps

    def _window_path(self, interface: str) -> str:
        return f"{self.window_directory}/{interface}.window"

    def _require_no_impairment_in_flight(self, node_name: str, interface: str) -> None:
        deadline = time.monotonic() + self.reachability_timeout_seconds
        while self._qdisc_kind(node_name, interface) == "netem":
            if time.monotonic() >= deadline:
                raise CommandFailed(
                    f"{node_name} is still impaired from an earlier cycle, so this one would "
                    "have measured the tail of the previous partition"
                )
            time.sleep(5)

    def _qdisc_kind(self, node_name: str, interface: str) -> str:
        command = f"tc qdisc show dev {interface} | head -1 | cut -d' ' -f2"
        try:
            return self._read(node_name, command, self.probe_timeout_seconds)
        except CommandFailed:
            return "unreachable"

    def _require_unreachable(self, node_name: str) -> None:
        time.sleep(self.settle_seconds)
        started = time.monotonic()
        try:
            self._read(node_name, "true", self.probe_timeout_seconds)
        except CommandFailed:
            logger.info(
                "%s stopped answering after %.1fs, the partition is in effect",
                node_name,
                time.monotonic() - started,
            )
            return
        logger.error(
            "%s answered in %.1fs, %.0fs after the impairment was scheduled",
            node_name,
            time.monotonic() - started,
            self.settle_seconds + time.monotonic() - started,
        )
        raise CommandFailed(
            f"{node_name} still answers management traffic after a full partition was applied, "
            "so the impairment did not take effect and the measurement would be meaningless"
        )

    def _read(self, node_name: str, command: str, timeout_seconds: int = COMMAND_TIMEOUT_SECONDS) -> str:
        return self.shell.read(node_name, command, timeout_seconds).strip()


@dataclass(frozen=True)
class SpooledMgenDriver:
    shell: RemoteShell
    sender_node: str
    receiver_node: str
    protocol: str
    spool_directory: str = "/srv/testbed/mgen"
    run_id: str = "run"
    seconds_to_wait_for_the_sender_to_fall_silent: int = 15

    def start(self, script_name: str, duration_seconds: int) -> None:
        self._silence_any_earlier_run()
        self._empty_the_receiver_log()
        request = f"{self.run_id}\n{script_name}\n{duration_seconds}\n"
        self._remote(
            self.sender_node,
            f"cat > {self._path('request')} <<'REQUEST'\n{request}REQUEST",
        )

    def _silence_any_earlier_run(self) -> None:
        self._remote(self.sender_node, f"rm -f {shlex.quote(self._path('request'))}")
        self._ask_the_sender_to_stop()
        self._require_the_sender_to_be_silent()

    def _ask_the_sender_to_stop(self) -> None:
        self._remote(self.sender_node, f"{MGEN_KILL_COMMAND} 2>/dev/null; true")

    def _require_the_sender_to_be_silent(self) -> None:
        for _ in range(self.seconds_to_wait_for_the_sender_to_fall_silent):
            if not self._transmitting_process_ids():
                return
            time.sleep(1)
        raise CommandFailed(
            f"mgen is still running on {self.sender_node} as process "
            f"{self._transmitting_process_ids()} after "
            f"{self.seconds_to_wait_for_the_sender_to_fall_silent}s. It belongs to an earlier "
            "run, and starting on top of it would measure that run's traffic instead of this one"
        )

    def _transmitting_process_ids(self) -> str:
        return self._remote(self.sender_node, f"{MGEN_PROCESS_QUERY} || true").strip()

    def _empty_the_receiver_log(self) -> None:
        self._remote(
            self.receiver_node,
            f": > {shlex.quote(self._path('receiver.log'))}",
        )

    def stop(self) -> None:
        self._ask_the_sender_to_stop()

    def packets_sent(self) -> int:
        return self._count("SEND", self.sender_node, self._path(f"{self.run_id}.log"))

    def packets_received(self) -> int:
        return self._count("RECV", self.receiver_node, self._path("receiver.log"))

    def _count(self, event: str, node_name: str, path: str) -> int:
        counted = self._remote(
            node_name,
            f"grep -c {shlex.quote(f'{event} proto>{self.protocol}')} {shlex.quote(path)} "
            "2>/dev/null || true",
        )
        return int(counted.strip() or 0)

    def collect_logs(self, destination_directory: str) -> list[str]:
        return _write_each(
            destination_directory,
            (
                (
                    f"{node}.{role}.log",
                    self._remote(node, f"cat {shlex.quote(self._path(filename))}", LOG_COPY_TIMEOUT_SECONDS),
                )
                for node, role, filename in (
                    (self.sender_node, "sender", f"{self.run_id}.log"),
                    (self.receiver_node, "receiver", "receiver.log"),
                )
            ),
        )

    def _path(self, name: str) -> str:
        return f"{self.spool_directory}/{name}"

    def _remote(self, node_name: str, command: str, timeout_seconds: int = COMMAND_TIMEOUT_SECONDS) -> str:
        return self.shell.read(node_name, command, timeout_seconds)


# Writes one record per attempt
@dataclass(frozen=True)
class ProbeDriver:
    shell: RemoteShell
    sender_node: str
    run_id: str
    now: Callable[[], datetime]
    spool_directory: str = PROBE_SPOOL_DIRECTORY
    profile: str = PROBE_PROFILE

    def start(self, _script_name: str, duration_seconds: int) -> None:
        request = f"{self.run_id}\n{self.profile}\n{duration_seconds}\n"
        self._remote(
            self.sender_node,
            f"cat > {self._path(PROBE_REQUEST_FILE_NAME)} <<'REQUEST'\n{request}REQUEST",
        )
        logger.info("requested probe %s on %s at %s", self.run_id, self.sender_node, self.now())

    def stop(self) -> None:
        return None

    def packets_sent(self) -> int:
        return 0

    def packets_received(self) -> int:
        return 0

    def collect_logs(self, destination_directory: str) -> list[str]:
        return _write_each(
            destination_directory,
            (
                (
                    f"{self.sender_node}.probe.ndjson",
                    self._remote(
                        self.sender_node,
                        f"cat {shlex.quote(self._path(f'{self.run_id}.ndjson'))}",
                        LOG_COPY_TIMEOUT_SECONDS,
                    ),
                ),
            ),
        )

    def _path(self, name: str) -> str:
        return f"{self.spool_directory}/{name}"

    def _remote(self, node_name: str, command: str, timeout_seconds: int = COMMAND_TIMEOUT_SECONDS) -> str:
        return self.shell.read(node_name, command, timeout_seconds)


@dataclass(frozen=True)
class SpooledNodeMetricsCollector:
    shell: RemoteShell
    nodes: tuple[str, ...]
    spool_path: str = "/srv/testbed/metrics.ndjson"

    def mark(self) -> dict[str, int]:
        return {node: _empty_the_spool_on(self.shell, node, self.spool_path) for node in self.nodes}

    def collect(self, destination_directory: str, marks: Mapping[str, int]) -> list[str]:
        return _write_each(
            destination_directory,
            (
                (f"{node}.metrics.ndjson", self._read_samples_from(node, marks.get(node, 0)))
                for node in self.nodes
            ),
        )

    def _bytes_spooled_on(self, node: str) -> int:
        size = self.shell.read(
            node,
            f"ls -l {shlex.quote(self.spool_path)} 2>/dev/null | awk '{{print $5}}'",
        ).strip()
        return int(size or 0)

    def _read_samples_from(self, node: str, already_spooled_bytes: int) -> str:
        _require_an_unshrunk_spool(node, self.spool_path, already_spooled_bytes, self._bytes_spooled_on(node))
        samples = self.shell.read(
            node,
            f"tail -c +{already_spooled_bytes + 1} {shlex.quote(self.spool_path)} 2>/dev/null || true",
            LOG_COPY_TIMEOUT_SECONDS,
        )
        if samples.strip():
            return samples
        raise CommandFailed(
            f"{node} has nothing in {self.spool_path}, so this run would report no cost at all "
            "for it; check that the edge metrics collector is scheduled and running there"
        )


@dataclass(frozen=True)
class SpooledConvergenceCollector:
    shell: RemoteShell
    nodes: tuple[str, ...]
    spool_path: str = CONVERGENCE_SPOOL_PATH

    def mark(self) -> dict[str, int]:
        return {node: _empty_the_spool_on(self.shell, node, self.spool_path) for node in self.nodes}

    def collect(self, destination_directory: str, marks: Mapping[str, int]) -> list[str]:
        return _write_each(
            destination_directory,
            (
                (f"{node}.convergence.ndjson", self._read_appended_since(node, marks.get(node, 0)))
                for node in self.nodes
            ),
        )

    def _bytes_spooled_on(self, node: str) -> int:
        size = self.shell.read(
            node,
            f"ls -l {shlex.quote(self.spool_path)} 2>/dev/null | awk '{{print $5}}'",
        ).strip()
        return int(size or 0)

    def _read_appended_since(self, node: str, already_spooled_bytes: int) -> str:
        _require_an_unshrunk_spool(node, self.spool_path, already_spooled_bytes, self._bytes_spooled_on(node))
        return self.shell.read(
            node,
            f"tail -c +{already_spooled_bytes + 1} {shlex.quote(self.spool_path)} 2>/dev/null || true",
            LOG_COPY_TIMEOUT_SECONDS,
        )


def _empty_the_spool_on(shell: RemoteShell, node: str, spool_path: str) -> int:
    quoted = shlex.quote(spool_path)
    size = shell.read(
        node, f"[ ! -f {quoted} ] || : > {quoted}; ls -l {quoted} 2>/dev/null | awk '{{print $5}}'"
    ).strip()
    return int(size or 0)


def _require_an_unshrunk_spool(node: str, spool_path: str, marked_bytes: int, spooled_bytes: int) -> None:
    if spooled_bytes >= marked_bytes:
        return
    raise CommandFailed(
        f"{spool_path} on {node} holds {spooled_bytes} bytes but held {marked_bytes} when the run "
        "started, so the size cap emptied it during the run and the lines this run appended "
        "before that are gone; rerun it"
    )


def _write_each(destination_directory: str, named_contents: Iterable[tuple[str, str]]) -> list[str]:
    destination = Path(destination_directory)
    destination.mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    for filename, content in named_contents:
        local = destination / filename
        local.write_text(content)
        written.append(str(local))
    return written
