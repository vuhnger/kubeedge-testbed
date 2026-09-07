from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from orchestrator import NoTraffic, PartitionCycle, PlanError, PodChurnCycle, ProbeTraffic, load_plan
from orchestrator.plan import CYCLE_PARSERS, TRAFFIC_PARSERS
from testbed.arms import ARM_SHAPES, DEFAULT_ARM, SUPPORTED_ARMS, shape_of

MINIMAL_PLAN = {
    "name": "unit",
    "environment": "staging",
    "repetitions": 2,
    "traffic": {"script": "constant-udp.mgn", "protocol": "UDP", "duration_seconds": 60},
    "cycles": [
        {
            "target_node": "staging-edge-2",
            "hold_seconds": 5,
            "recover_seconds": 5,
            "impairment": {"loss_percent": 100},
        }
    ],
}

IDLE_PLAN = {
    "name": "idle",
    "environment": "staging",
    "traffic": {"kind": "none"},
    "baseline_seconds": 120,
}


def write_plan(directory: Path, document: dict) -> Path:
    path = directory / "unit.yaml"
    path.write_text(yaml.safe_dump(document))
    return path


def test_a_plan_without_an_arm_is_the_edgemesh_arm(tmp_path: Path) -> None:
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))
    assert plan.arm == DEFAULT_ARM == "edgemesh", (
        "every run before arms existed went through EdgeMesh, so an unlabelled plan must keep that label"
    )


def test_an_unknown_arm_is_rejected_with_the_supported_ones(tmp_path: Path) -> None:
    document = {**MINIMAL_PLAN, "arm": "meshless"}
    with pytest.raises(PlanError, match="arm 'meshless' is not one of"):
        load_plan(write_plan(tmp_path, document))


def test_a_misspelled_top_level_key_is_rejected_rather_than_ignored(tmp_path: Path) -> None:
    document = {**MINIMAL_PLAN, "arms": "direct"}
    with pytest.raises(PlanError, match="unknown top-level keys \\['arms'\\]"):
        load_plan(write_plan(tmp_path, document))


def test_every_supported_arm_has_a_shape() -> None:
    for arm in SUPPORTED_ARMS:
        assert shape_of(arm) == ARM_SHAPES[arm]
    with pytest.raises(KeyError):
        shape_of("meshless")


def test_a_plan_with_traffic_and_no_cycles_is_rejected(tmp_path: Path) -> None:
    document = {**MINIMAL_PLAN, "cycles": []}
    with pytest.raises(PlanError, match="at least one entry under 'cycles'"):
        load_plan(write_plan(tmp_path, document))


def test_an_idle_plan_may_have_no_cycles(tmp_path: Path) -> None:
    plan = load_plan(write_plan(tmp_path, IDLE_PLAN))
    assert plan.is_idle
    assert isinstance(plan.traffic, NoTraffic)
    assert plan.cycles == ()
    assert plan.total_seconds == 120


def test_an_idle_plan_without_a_baseline_is_rejected(tmp_path: Path) -> None:
    document = {**IDLE_PLAN, "baseline_seconds": 0}
    with pytest.raises(PlanError, match="measures nothing"):
        load_plan(write_plan(tmp_path, document))


def test_an_idle_plan_that_names_a_script_is_rejected(tmp_path: Path) -> None:
    document = {**IDLE_PLAN, "traffic": {"kind": "none", "script": "constant-udp.mgn"}}
    with pytest.raises(PlanError, match="names \\['script'\\]"):
        load_plan(write_plan(tmp_path, document))


def test_an_unknown_traffic_kind_is_rejected(tmp_path: Path) -> None:
    document = {**MINIMAL_PLAN, "traffic": {"kind": "iperf"}}
    with pytest.raises(PlanError, match="traffic kind 'iperf' is not one of"):
        load_plan(write_plan(tmp_path, document))


def test_probe_traffic_runs_only_under_the_edgemesh_arm(tmp_path: Path) -> None:
    probe = {"kind": "probe", "protocol": "TCP", "duration_seconds": 60}
    plan = load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "traffic": probe}))
    assert isinstance(plan.traffic, ProbeTraffic)

    with pytest.raises(PlanError, match="runs only under the 'edgemesh' arm"):
        load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "arm": "direct", "traffic": probe}))


def test_probe_traffic_takes_no_script(tmp_path: Path) -> None:
    probe = {"kind": "probe", "protocol": "TCP", "duration_seconds": 60, "script": "x.mgn"}
    with pytest.raises(PlanError, match="takes no 'script'"):
        load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "traffic": probe}))


def test_an_unknown_cycle_kind_is_rejected(tmp_path: Path) -> None:
    cycle = {**MINIMAL_PLAN["cycles"][0], "kind": "node-reboot"}
    with pytest.raises(PlanError, match="cycle kind 'node-reboot' is not one of"):
        load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "cycles": [cycle]}))


def test_a_cycle_without_a_kind_is_a_partition(tmp_path: Path) -> None:
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))
    assert isinstance(plan.cycles[0], PartitionCycle)
    assert plan.cycles[0].kind == "partition"


def test_a_pod_churn_cycle_needs_a_ready_timeout(tmp_path: Path) -> None:
    churn = {"kind": "pod-churn", "target_node": "staging-edge-2", "recover_seconds": 30}
    with pytest.raises(PlanError, match="ready_timeout_seconds"):
        load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "cycles": [churn]}))

    plan = load_plan(
        write_plan(tmp_path, {**MINIMAL_PLAN, "cycles": [{**churn, "ready_timeout_seconds": 90}]})
    )
    cycle = plan.cycles[0]
    assert isinstance(cycle, PodChurnCycle)
    assert cycle.expected_seconds == 90 + 30, (
        "the plan's total duration must bound the wait for the replacement pod, "
        "or an operator would read a churn plan as shorter than it can be"
    )


def test_every_parser_table_names_the_kind_its_dataclass_declares() -> None:
    assert set(CYCLE_PARSERS) == {PartitionCycle.kind, PodChurnCycle.kind}
    assert set(TRAFFIC_PARSERS) == {"mgen", ProbeTraffic.kind, NoTraffic.kind}
