from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


class PlanError(ValueError):
    pass


FULL_LOSS_PERCENT = 100.0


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


@dataclass(frozen=True)
class TrafficProfile:
    script: str
    protocol: str
    duration_seconds: int


@dataclass(frozen=True)
class ExperimentPlan:
    name: str
    environment: str
    traffic: TrafficProfile
    cycles: Sequence[PartitionCycle]
    repetitions: int
    baseline_seconds: int = 0

    @property
    def total_seconds(self) -> int:
        cycle_seconds = sum(cycle.hold_seconds + cycle.recover_seconds for cycle in self.cycles)
        return self.baseline_seconds + self.repetitions * cycle_seconds


SUPPORTED_PROTOCOLS = ("UDP", "TCP")


def load_plan(path: Path) -> ExperimentPlan:
    document = yaml.safe_load(path.read_text())
    if not isinstance(document, dict):
        raise PlanError(f"{path}: expected a mapping at the top level")

    traffic = _parse_traffic(document.get("traffic"), path)
    cycles = tuple(_parse_cycle(entry, path) for entry in document.get("cycles") or [])
    if not cycles:
        raise PlanError(f"{path}: an experiment plan needs at least one entry under 'cycles'")

    repetitions = int(document.get("repetitions", 1))
    if repetitions < 1:
        raise PlanError(f"{path}: 'repetitions' must be at least 1")

    baseline_seconds = int(document.get("baseline_seconds", 0))
    if baseline_seconds < 0:
        raise PlanError(f"{path}: 'baseline_seconds' cannot be negative")

    return ExperimentPlan(
        name=_required_string(document, "name", path),
        environment=_required_string(document, "environment", path),
        traffic=traffic,
        cycles=cycles,
        repetitions=repetitions,
        baseline_seconds=baseline_seconds,
    )


def _parse_traffic(section: Any, path: Path) -> TrafficProfile:
    if not isinstance(section, dict):
        raise PlanError(f"{path}: 'traffic' is required and must be a mapping")

    protocol = _required_string(section, "protocol", path).upper()
    if protocol not in SUPPORTED_PROTOCOLS:
        raise PlanError(f"{path}: traffic protocol '{protocol}' is not one of {SUPPORTED_PROTOCOLS}")

    duration_seconds = int(section.get("duration_seconds", 0))
    if duration_seconds < 1:
        raise PlanError(f"{path}: 'traffic.duration_seconds' must be at least 1")

    return TrafficProfile(
        script=_required_string(section, "script", path),
        protocol=protocol,
        duration_seconds=duration_seconds,
    )


def _parse_cycle(entry: Any, path: Path) -> PartitionCycle:
    if not isinstance(entry, dict):
        raise PlanError(f"{path}: every entry under 'cycles' must be a mapping")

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


def _required_string(document: Mapping[str, Any], key: str, path: Path) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value:
        raise PlanError(f"{path}: '{key}' is required and must be a non-empty string")
    return value
