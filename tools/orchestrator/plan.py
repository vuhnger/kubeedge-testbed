from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from testbed.arms import DEFAULT_ARM, SUPPORTED_ARMS

FULL_LOSS_PERCENT = 100
KNOWN_KEYS = {"name", "environment", "arm", "traffic", "cycles", "repetitions", "baseline_seconds"}


class PlanError(ValueError):
    pass


def _check(path: Path, ok: bool, message: str) -> None:
    if not ok:
        raise PlanError(f"{path}: {message}")


def _text(path: Path, section: dict[str, Any], key: str) -> str:
    value = section.get(key)
    _check(
        path, isinstance(value, str) and bool(value), f"'{key}' is required and must be a non-empty string"
    )
    return value


def _number(path: Path, section: dict[str, Any], key: str, minimum: float, default: float = 0) -> float:
    value = section.get(key, default)
    _check(path, isinstance(value, int | float) and value >= minimum, f"'{key}' must be at least {minimum}")
    return value


def _traffic(path: Path, section: Any) -> dict[str, Any]:
    _check(path, isinstance(section, dict), "'traffic' is required and must be a mapping")
    kind = section.get("kind", "mgen")
    _check(
        path,
        kind in ("mgen", "probe", "none"),
        f"traffic kind '{kind}' is not one of ('mgen', 'probe', 'none')",
    )
    if kind == "none":
        named = sorted(set(section) - {"kind"})
        _check(path, not named, f"an idle plan names {named} under 'traffic' that it will never run")
        return {"kind": kind}
    protocol = _text(path, section, "protocol").upper()
    _check(path, protocol in ("UDP", "TCP"), f"traffic protocol '{protocol}' is not one of ('UDP', 'TCP')")
    traffic = {
        "kind": kind,
        "protocol": protocol,
        "duration_seconds": int(_number(path, section, "duration_seconds", 1)),
    }
    if kind == "mgen":
        return traffic | {"script": _text(path, section, "script")}
    _check(path, "script" not in section, "probe traffic takes no 'script'")
    return traffic


def _cycle(path: Path, entry: Any) -> dict[str, Any]:
    _check(path, isinstance(entry, dict), "every entry under 'cycles' must be a mapping")
    kind = entry.get("kind", "partition")
    _check(
        path,
        kind in ("partition", "pod-churn"),
        f"cycle kind '{kind}' is not one of ('partition', 'pod-churn')",
    )
    cycle = {
        "kind": kind,
        "target_node": _text(path, entry, "target_node"),
        "recover_seconds": int(_number(path, entry, "recover_seconds", 1)),
    }
    if kind == "pod-churn":
        return cycle | {"ready_timeout_seconds": int(_number(path, entry, "ready_timeout_seconds", 1))}
    impairment = entry.get("impairment") or {}
    loss = float(_number(path, impairment, "loss_percent", 0, 0.0))
    _check(path, loss <= FULL_LOSS_PERCENT, "'impairment.loss_percent' must be between 0 and 100")
    return cycle | {
        "hold_seconds": int(_number(path, entry, "hold_seconds", 1)),
        "delay_ms": int(impairment.get("delay_ms", 0)),
        "jitter_ms": int(impairment.get("jitter_ms", 0)),
        "loss_percent": loss,
    }


def load_plan(path: Path) -> dict[str, Any]:
    document = yaml.safe_load(path.read_text())
    _check(path, isinstance(document, dict), "expected a mapping at the top level")
    unknown = sorted(set(document) - KNOWN_KEYS)
    _check(path, not unknown, f"unknown top-level keys {unknown}; the known keys are {sorted(KNOWN_KEYS)}")
    arm = document.get("arm", DEFAULT_ARM)
    _check(path, arm in SUPPORTED_ARMS, f"arm '{arm}' is not one of {SUPPORTED_ARMS}")

    traffic = _traffic(path, document.get("traffic"))
    cycles = [_cycle(path, entry) for entry in document.get("cycles") or []]
    baseline = int(_number(path, document, "baseline_seconds", 0))
    if traffic["kind"] == "none":
        _check(
            path, baseline >= 1, "an idle plan needs 'baseline_seconds' of at least 1, or it measures nothing"
        )
    else:
        _check(path, bool(cycles), "a plan with traffic needs at least one entry under 'cycles'")
    _check(
        path,
        traffic["kind"] != "probe" or arm == "edgemesh",
        f"probe traffic runs only under the 'edgemesh' arm, not '{arm}'",
    )

    return {
        "name": _text(path, document, "name"),
        "environment": _text(path, document, "environment"),
        "arm": arm,
        "traffic": traffic,
        "cycles": cycles,
        "repetitions": int(_number(path, document, "repetitions", 1, 1)),
        "baseline_seconds": baseline,
    }
