from __future__ import annotations

import shlex
import subprocess
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from testbed.topology import CLOUD_ROLE, EDGE_ROLE, TRAFFIC_ROLE_LABEL

from .plan import FULL_LOSS_PERCENT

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
SSH_TRANSPORT_FAILURE = 255
COMMAND_TIMEOUT = 60
LOG_COPY_TIMEOUT = 300
REACHABILITY_TIMEOUT = 300
SETTLE = 1
PROBE_TIMEOUT = 8
SCHEDULE_TIMEOUT = 15
CONFIRMATION = 5
WINDOW_TIMEOUT = 15
SENDER_SILENCE_TIMEOUT = 15
HOLD_PROGRAM = "/usr/local/bin/netem-hold"
WINDOW_DIRECTORY = "/srv/testbed/netem"
MGEN_DIRECTORY = "/srv/testbed/mgen"
PROBE_DIRECTORY = "/srv/testbed/probe"
METRICS_SPOOL = "/srv/testbed/metrics.ndjson"
CONVERGENCE_SPOOL = "/srv/testbed/convergence.ndjson"


class RunError(RuntimeError):
    pass


class CommandFailed(RunError):
    def __init__(self, message: str, exit_code: int | None = None) -> None:
        super().__init__(message)
        self.exit_code = exit_code

    @property
    def was_answered_by_the_node(self) -> bool:
        return self.exit_code not in (None, SSH_TRANSPORT_FAILURE)


def now() -> datetime:
    return datetime.now(UTC)


def run_command(argv: list[str], timeout: int) -> str:
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as error:
        raise CommandFailed(f"{shlex.join(argv)} timed out after {timeout}s") from error
    if completed.returncode != 0:
        raise CommandFailed(
            f"{shlex.join(argv)} exited with {completed.returncode}: {completed.stderr.strip()}",
            exit_code=completed.returncode,
        )
    return completed.stdout


@dataclass
class Environment:
    name: str
    ssh_user_by_node: dict[str, str]
    address_by_node: dict[str, str]
    data_interface_by_node: dict[str, str]
    node_by_traffic_role: dict[str, str]
    cloud_node: str
    edge_nodes: tuple[str, ...] = ()

    @property
    def jump_host(self) -> str:
        return f"{self.ssh_user_by_node[self.cloud_node]}@{self.address_by_node[self.cloud_node]}"

    def ssh(self, node: str, command: str, timeout: int = COMMAND_TIMEOUT) -> str:
        if node not in self.address_by_node:
            raise CommandFailed(f"node '{node}' is not in the inventory")
        target = f"{self.ssh_user_by_node[node]}@{self.address_by_node[node]}"
        proxy = ["-o", f"ProxyJump={self.jump_host}"] if self.jump_host != target else []
        return run_command(["ssh", *SSH_OPTIONS, *proxy, target, command], timeout)

    def kubectl(self, arguments: str) -> str:
        return self.ssh(self.cloud_node, f"sudo k3s kubectl {arguments}", 30)

    def data_interface_of(self, node: str) -> str:
        if node not in self.data_interface_by_node:
            raise RunError(f"node '{node}' has no data interface in the {self.name} inventory")
        return self.data_interface_by_node[node]

    def node_with_traffic_role(self, role: str) -> str:
        if role not in self.node_by_traffic_role:
            raise RunError(f"the {self.name} topology declares no node with '{TRAFFIC_ROLE_LABEL}: {role}'")
        return self.node_by_traffic_role[role]


def load_environment(repository_root: Path, name: str) -> Environment:
    def read(kind: str) -> dict[str, Any]:
        path = repository_root / "infra/ansible/inventory" / f"{name}.{kind}.yaml"
        if not path.exists():
            raise RunError(f"{path} is missing; run 'uv run testbed generate' and 'terraform apply'")
        document = yaml.safe_load(path.read_text())
        if not isinstance(document, dict):
            raise RunError(f"{path}: expected a mapping at the top level")
        return document

    static, addresses = read("static"), read("addresses")
    hosts: dict[str, dict[str, Any]] = {}
    for group in ((static.get("all") or {}).get("children") or {}).values():
        hosts.update((group or {}).get("hosts") or {})
    declared = (addresses.get("all") or {}).get("hosts") or {}

    cloud_nodes = [node for node, values in hosts.items() if values.get("testbed_role") == CLOUD_ROLE]
    if len(cloud_nodes) != 1:
        raise RunError(f"the {name} inventory names {len(cloud_nodes)} cloud nodes, expected one")

    address_by_node = {}
    for node, values in hosts.items():
        address = (declared.get(node) or {}).get("ansible_host") or values.get("ansible_host")
        if not address:
            raise RunError(f"the {name} inventory has no address for '{node}'")
        address_by_node[node] = address

    labels = {node: values.get("testbed_labels") or {} for node, values in hosts.items()}
    return Environment(
        name=name,
        ssh_user_by_node={node: values["ansible_user"] for node, values in hosts.items()},
        address_by_node=address_by_node,
        data_interface_by_node={
            node: values["testbed_data_interface"]
            for node, values in hosts.items()
            if values.get("testbed_data_interface")
        },
        node_by_traffic_role={
            labels[node][TRAFFIC_ROLE_LABEL]: node for node in hosts if TRAFFIC_ROLE_LABEL in labels[node]
        },
        cloud_node=cloud_nodes[0],
        edge_nodes=tuple(
            sorted(node for node, values in hosts.items() if values.get("testbed_role") == EDGE_ROLE)
        ),
    )


def _read(env: Environment, node: str, command: str, timeout: int = COMMAND_TIMEOUT) -> str:
    return env.ssh(node, command, timeout).strip()


def _window_path(interface: str) -> str:
    return f"{WINDOW_DIRECTORY}/{interface}.window"


def netem_apply(env: Environment, node: str, interface: str, cycle: dict[str, Any]) -> None:
    deadline = time.monotonic() + REACHABILITY_TIMEOUT
    while True:
        try:
            qdisc = _read(
                env, node, f"tc qdisc show dev {interface} | head -1 | cut -d' ' -f2", PROBE_TIMEOUT
            )
        except CommandFailed:
            qdisc = "unreachable"
        if qdisc != "netem":
            break
        if time.monotonic() >= deadline:
            raise CommandFailed(
                f"{node} is still impaired from an earlier cycle, so this one would "
                "have measured the tail of the previous partition"
            )
        time.sleep(5)

    hold = cycle["hold_seconds"]
    arguments = []
    if cycle["delay_ms"] > 0:
        arguments += ["delay", f"{cycle['delay_ms']}ms"]
        if cycle["jitter_ms"] > 0:
            arguments += [f"{cycle['jitter_ms']}ms"]
    if cycle["loss_percent"] > 0:
        arguments += ["loss", f"{cycle['loss_percent']}%"]
    command = " ".join([HOLD_PROGRAM, interface, str(hold), *arguments])
    if cycle["loss_percent"] < FULL_LOSS_PERCENT:
        _read(env, node, command, SCHEDULE_TIMEOUT)
        return

    needed = CONFIRMATION + SETTLE + PROBE_TIMEOUT
    if hold <= needed:
        raise CommandFailed(
            f"a {hold}s partition leaves no room to confirm itself: confirming it takes up to "
            f"{needed}s, so the probe would land after the impairment had already expired, and a "
            "recovered node looks exactly like an impairment that never took effect"
        )
    try:
        _read(env, node, command, CONFIRMATION)
    except CommandFailed as error:
        if error.was_answered_by_the_node:
            raise
    time.sleep(SETTLE)
    try:
        _read(env, node, "true", PROBE_TIMEOUT)
    except CommandFailed:
        return
    raise CommandFailed(
        f"{node} still answers management traffic after a full partition was applied, "
        "so the impairment did not take effect and the measurement would be meaningless"
    )


def netem_clear(env: Environment, node: str, interface: str) -> None:
    command = (
        f"if tc qdisc del dev {interface} root 2>/dev/null; then "
        f"printf 'restored %s\\n' \"$(jq -n now)\" >> {_window_path(interface)}; fi; true"
    )
    deadline = time.monotonic() + REACHABILITY_TIMEOUT
    while True:
        try:
            _read(env, node, command)
            return
        except CommandFailed:
            if time.monotonic() >= deadline:
                raise
            time.sleep(5)


def netem_window(env: Environment, node: str, interface: str) -> tuple[datetime, datetime]:
    deadline = time.monotonic() + WINDOW_TIMEOUT
    while True:
        stamps: dict[str, datetime] = {}
        for line in _read(env, node, f"cat {_window_path(interface)} 2>/dev/null || true").splitlines():
            event, _, epoch = line.partition(" ")
            try:
                stamps.setdefault(event, datetime.fromtimestamp(float(epoch), UTC))
            except ValueError as error:
                raise CommandFailed(f"{node} wrote an unreadable window stamp '{line}'") from error
        if "impaired" in stamps and "restored" in stamps:
            return stamps["impaired"], stamps["restored"]
        if time.monotonic() >= deadline:
            missing = sorted({"impaired", "restored"} - stamps.keys())
            raise CommandFailed(
                f"{node} has no {missing} stamp for {interface} after {WINDOW_TIMEOUT}s, and a "
                "partition is only measured when the node stamped both when the impairment took "
                "effect and when it was lifted"
            )
        time.sleep(1)


def write_files(directory: str, files: list[tuple[str, str]]) -> list[str]:
    Path(directory).mkdir(parents=True, exist_ok=True)
    written = []
    for name, content in files:
        (Path(directory) / name).write_text(content)
        written.append(str(Path(directory) / name))
    return written


class Traffic:
    def __init__(self, env: Environment, traffic: dict[str, Any], run_id: str) -> None:
        self.env = env
        self.kind = traffic["kind"]
        self.protocol = traffic["protocol"]
        self.run_id = run_id
        self.sender = env.node_with_traffic_role("sender")
        self.receiver = env.node_with_traffic_role("receiver") if self.kind == "mgen" else None

    def _write_request(self, path: str, lines: str) -> None:
        self.env.ssh(self.sender, f"cat > {path} <<'REQUEST'\n{lines}REQUEST")

    def _sender_pids(self) -> str:
        return self.env.ssh(self.sender, "pgrep -x mgen || true").strip()

    def start(self, script: str, duration: int) -> None:
        if self.kind == "probe":
            self._write_request(f"{PROBE_DIRECTORY}/request", f"{self.run_id}\nconstant\n{duration}\n")
            return
        request = f"{MGEN_DIRECTORY}/request"
        self.env.ssh(self.sender, f"rm -f {shlex.quote(request)}")
        self.stop()
        for _ in range(SENDER_SILENCE_TIMEOUT):
            if not self._sender_pids():
                break
            time.sleep(1)
        else:
            raise CommandFailed(
                f"mgen is still running on {self.sender} as process {self._sender_pids()} after "
                f"{SENDER_SILENCE_TIMEOUT}s. It belongs to an earlier run, and starting on top of it "
                "would measure that run's traffic instead of this one"
            )
        self.env.ssh(self.receiver, f": > {shlex.quote(f'{MGEN_DIRECTORY}/receiver.log')}")
        self._write_request(request, f"{self.run_id}\n{script}\n{duration}\n")

    def stop(self) -> None:
        if self.kind == "mgen":
            self.env.ssh(self.sender, "killall mgen 2>/dev/null; true")

    def _count(self, event: str, node: str, name: str) -> int:
        pattern = shlex.quote(f"{event} proto>{self.protocol}")
        path = shlex.quote(f"{MGEN_DIRECTORY}/{name}")
        return int(self.env.ssh(node, f"grep -c {pattern} {path} 2>/dev/null || true").strip() or 0)

    def sent(self) -> int:
        return self._count("SEND", self.sender, f"{self.run_id}.log")

    def received(self) -> int:
        return self._count("RECV", self.receiver, "receiver.log")

    def collect(self, directory: str) -> list[str]:
        if self.kind == "probe":
            sources = [
                (self.sender, f"{PROBE_DIRECTORY}/{self.run_id}.ndjson", f"{self.sender}.probe.ndjson")
            ]
        else:
            sources = [
                (self.sender, f"{MGEN_DIRECTORY}/{self.run_id}.log", f"{self.sender}.sender.log"),
                (self.receiver, f"{MGEN_DIRECTORY}/receiver.log", f"{self.receiver}.receiver.log"),
            ]
        return write_files(
            directory,
            [
                (name, self.env.ssh(node, f"cat {shlex.quote(path)}", LOG_COPY_TIMEOUT))
                for node, path, name in sources
            ],
        )


def _spool_size(env: Environment, node: str, path: str) -> int:
    return int(env.ssh(node, f"ls -l {shlex.quote(path)} 2>/dev/null | awk '{{print $5}}'").strip() or 0)


def spool_mark(env: Environment, nodes: tuple[str, ...], path: str) -> dict[str, int]:
    quoted = shlex.quote(path)
    return {
        node: int(
            env.ssh(
                node, f"[ ! -f {quoted} ] || : > {quoted}; ls -l {quoted} 2>/dev/null | awk '{{print $5}}'"
            ).strip()
            or 0
        )
        for node in nodes
    }


def spool_collect(
    env: Environment, path: str, marks: dict[str, int], directory: str, require_samples: bool = False
) -> list[str]:
    files = []
    for node, marked in marks.items():
        size = _spool_size(env, node, path)
        if size < marked:
            raise CommandFailed(
                f"{path} on {node} holds {size} bytes but held {marked} when the run started, so "
                "the size cap emptied it during the run and the lines this run appended before "
                "that are gone; rerun it"
            )
        samples = env.ssh(
            node, f"tail -c +{marked + 1} {shlex.quote(path)} 2>/dev/null || true", LOG_COPY_TIMEOUT
        )
        if require_samples and not samples.strip():
            raise CommandFailed(
                f"{node} has nothing in {path}, so this run would report no cost at all for it; "
                "check that the edge metrics collector is scheduled and running there"
            )
        files.append((f"{node}.{Path(path).stem}.ndjson", samples))
    return write_files(directory, files)
