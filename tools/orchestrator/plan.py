from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import yaml
from testbed.arms import DEFAULT_ARM, SUPPORTED_ARMS


class PlanError(ValueError):
    pass


FULL_LOSS_PERCENT = 100.0
SUPPORTED_PROTOCOLS = ("UDP", "TCP")
ARM_THAT_SERVES_THE_PROBE = "edgemesh"

KNOWN_PLAN_KEYS = frozenset(
    {"name", "environment", "arm", "traffic", "cycles", "repetitions", "baseline_seconds"}
)


@dataclass(frozen=True)
class Impairment:
    delay_ms: int
    jitter_ms: int
    loss_percent: float

    @property
    def is_full_partition(self) -> bool:
        return self.loss_percent >= FULL_LOSS_PERCENT


@dataclass(frozen=True)
class PartitionCycle:
    target_node: str
    impairment: Impairment
    hold_seconds: int
    recover_seconds: int
    kind: ClassVar[str] = "partition"

    @property
    def expected_seconds(self) -> int:
        return self.hold_seconds + self.recover_seconds


@dataclass(frozen=True)
class PodChurnCycle:
    target_node: str
    recover_seconds: int
    ready_timeout_seconds: int
    kind: ClassVar[str] = "pod-churn"

    @property
    def expected_seconds(self) -> int:
        return self.ready_timeout_seconds + self.recover_seconds


Cycle = PartitionCycle | PodChurnCycle


@dataclass(frozen=True)
class MgenTraffic:
    script: str
    protocol: str
    duration_seconds: int
    kind: ClassVar[str] = "mgen"


@dataclass(frozen=True)
class ProbeTraffic:
    protocol: str
    duration_seconds: int
    kind: ClassVar[str] = "probe"


@dataclass(frozen=True)
class NoTraffic:
    kind: ClassVar[str] = "none"


Traffic = MgenTraffic | ProbeTraffic | NoTraffic


@dataclass(frozen=True)
class ExperimentPlan:
    name: str
    environment: str
    arm: str
    traffic: Traffic
    cycles: Sequence[Cycle]
    repetitions: int
    baseline_seconds: int = 0

    @property
    def is_idle(self) -> bool:
        return isinstance(self.traffic, NoTraffic)

    @property
    def total_seconds(self) -> int:
        cycle_seconds = sum(cycle.expected_seconds for cycle in self.cycles)
        return self.baseline_seconds + self.repetitions * cycle_seconds


def load_plan(path: Path) -> ExperimentPlan:
    document = yaml.safe_load(path.read_text())
    if not isinstance(document, dict):
        raise PlanError(f"{path}: expected a mapping at the top level")
    _refuse_unknown_keys(document, path)

    arm = document.get("arm", DEFAULT_ARM)
    if arm not in SUPPORTED_ARMS:
        raise PlanError(f"{path}: arm '{arm}' is not one of {SUPPORTED_ARMS}")

    traffic = _parse_traffic(document.get("traffic"), path)
    cycles = tuple(_parse_cycle(entry, path) for entry in document.get("cycles") or [])

    repetitions = int(document.get("repetitions", 1))
    if repetitions < 1:
        raise PlanError(f"{path}: 'repetitions' must be at least 1")

    baseline_seconds = int(document.get("baseline_seconds", 0))
    if baseline_seconds < 0:
        raise PlanError(f"{path}: 'baseline_seconds' cannot be negative")

    plan = ExperimentPlan(
        name=_required_string(document, "name", path),
        environment=_required_string(document, "environment", path),
        arm=arm,
        traffic=traffic,
        cycles=cycles,
        repetitions=repetitions,
        baseline_seconds=baseline_seconds,
    )
    _require_the_plan_to_measure_something(plan, path)
    return plan


def _refuse_unknown_keys(document: Mapping[str, Any], path: Path) -> None:
    unknown = sorted(set(document) - KNOWN_PLAN_KEYS)
    if unknown:
        raise PlanError(
            f"{path}: unknown top-level keys {unknown}; the known keys are {sorted(KNOWN_PLAN_KEYS)}. "
            "A misspelled key would silently fall back to its default and mislabel the run"
        )


def _require_the_plan_to_measure_something(plan: ExperimentPlan, path: Path) -> None:
    if plan.is_idle:
        if plan.baseline_seconds < 1:
            raise PlanError(
                f"{path}: an idle plan needs 'baseline_seconds' of at least 1, or it measures nothing"
            )
        return
    if not plan.cycles:
        raise PlanError(f"{path}: a plan with traffic needs at least one entry under 'cycles'")
    if isinstance(plan.traffic, ProbeTraffic) and plan.arm != ARM_THAT_SERVES_THE_PROBE:
        raise PlanError(
            f"{path}: probe traffic reaches the echo service through EdgeMesh, "
            f"so it runs only under the '{ARM_THAT_SERVES_THE_PROBE}' arm, not '{plan.arm}'"
        )


def _parse_traffic(section: Any, path: Path) -> Traffic:
    if not isinstance(section, dict):
        raise PlanError(f"{path}: 'traffic' is required and must be a mapping")

    kind = section.get("kind", MgenTraffic.kind)
    parser = TRAFFIC_PARSERS.get(kind)
    if parser is None:
        raise PlanError(f"{path}: traffic kind '{kind}' is not one of {tuple(TRAFFIC_PARSERS)}")
    return parser(section, path)


def _parse_mgen_traffic(section: Mapping[str, Any], path: Path) -> MgenTraffic:
    return MgenTraffic(
        script=_required_string(section, "script", path),
        protocol=_parse_protocol(section, path),
        duration_seconds=_parse_duration(section, path),
    )


def _parse_probe_traffic(section: Mapping[str, Any], path: Path) -> ProbeTraffic:
    if "script" in section:
        raise PlanError(f"{path}: probe traffic takes no 'script'; the probe image owns its request shape")
    return ProbeTraffic(
        protocol=_parse_protocol(section, path),
        duration_seconds=_parse_duration(section, path),
    )


def _parse_no_traffic(section: Mapping[str, Any], path: Path) -> NoTraffic:
    named = sorted(set(section) - {"kind"})
    if named:
        raise PlanError(f"{path}: an idle plan names {named} under 'traffic' that it will never run")
    return NoTraffic()


TRAFFIC_PARSERS: dict[str, Callable[[Mapping[str, Any], Path], Traffic]] = {
    MgenTraffic.kind: _parse_mgen_traffic,
    ProbeTraffic.kind: _parse_probe_traffic,
    NoTraffic.kind: _parse_no_traffic,
}


def _parse_protocol(section: Mapping[str, Any], path: Path) -> str:
    protocol = _required_string(section, "protocol", path).upper()
    if protocol not in SUPPORTED_PROTOCOLS:
        raise PlanError(f"{path}: traffic protocol '{protocol}' is not one of {SUPPORTED_PROTOCOLS}")
    return protocol


def _parse_duration(section: Mapping[str, Any], path: Path) -> int:
    duration_seconds = int(section.get("duration_seconds", 0))
    if duration_seconds < 1:
        raise PlanError(f"{path}: 'traffic.duration_seconds' must be at least 1")
    return duration_seconds


def _parse_cycle(entry: Any, path: Path) -> Cycle:
    if not isinstance(entry, dict):
        raise PlanError(f"{path}: every entry under 'cycles' must be a mapping")

    kind = entry.get("kind", PartitionCycle.kind)
    parser = CYCLE_PARSERS.get(kind)
    if parser is None:
        raise PlanError(f"{path}: cycle kind '{kind}' is not one of {tuple(CYCLE_PARSERS)}")
    return parser(entry, path)


def _parse_partition_cycle(entry: Mapping[str, Any], path: Path) -> PartitionCycle:
    impairment = entry.get("impairment") or {}
    loss_percent = float(impairment.get("loss_percent", 0.0))
    if not 0.0 <= loss_percent <= FULL_LOSS_PERCENT:
        raise PlanError(f"{path}: 'impairment.loss_percent' must be between 0 and 100")

    hold_seconds = int(entry.get("hold_seconds", 0))
    recover_seconds = int(entry.get("recover_seconds", 0))
    if hold_seconds < 1 or recover_seconds < 1:
        raise PlanError(f"{path}: 'hold_seconds' and 'recover_seconds' must both be at least 1")

    return PartitionCycle(
        target_node=_required_string(entry, "target_node", path),
        impairment=Impairment(
            delay_ms=int(impairment.get("delay_ms", 0)),
            jitter_ms=int(impairment.get("jitter_ms", 0)),
            loss_percent=loss_percent,
        ),
        hold_seconds=hold_seconds,
        recover_seconds=recover_seconds,
    )


def _parse_pod_churn_cycle(entry: Mapping[str, Any], path: Path) -> PodChurnCycle:
    recover_seconds = int(entry.get("recover_seconds", 0))
    ready_timeout_seconds = int(entry.get("ready_timeout_seconds", 0))
    if recover_seconds < 1:
        raise PlanError(f"{path}: a pod-churn cycle needs 'recover_seconds' of at least 1")
    if ready_timeout_seconds < 1:
        raise PlanError(
            f"{path}: a pod-churn cycle needs 'ready_timeout_seconds' of at least 1; "
            "it bounds how long the run waits for the replacement pod"
        )
    return PodChurnCycle(
        target_node=_required_string(entry, "target_node", path),
        recover_seconds=recover_seconds,
        ready_timeout_seconds=ready_timeout_seconds,
    )


CYCLE_PARSERS: dict[str, Callable[[Mapping[str, Any], Path], Cycle]] = {
    PartitionCycle.kind: _parse_partition_cycle,
    PodChurnCycle.kind: _parse_pod_churn_cycle,
}


def _required_string(document: Mapping[str, Any], key: str, path: Path) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value:
        raise PlanError(f"{path}: '{key}' is required and must be a non-empty string")
    return value
