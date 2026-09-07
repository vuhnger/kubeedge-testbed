from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from conftest import MINIMAL_PLAN, write_plan
from orchestrator import (
    MgenTraffic,
    NoTraffic,
    PartitionCycle,
    PlanError,
    PodChurnCycle,
    ProbeTraffic,
    load_plan,
)
from orchestrator.plan import CYCLE_PARSERS, TRAFFIC_PARSERS
from testbed.arms import ARM_SHAPES, DEFAULT_ARM, SUPPORTED_ARMS, shape_of

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
EXPERIMENT_FILES = sorted((REPOSITORY_ROOT / "experiments").glob("*.yaml"))

IDLE_PLAN = {
    "name": "idle",
    "environment": "staging",
    "traffic": {"kind": "none"},
    "baseline_seconds": 120,
}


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


def test_an_unsupported_protocol_is_rejected(tmp_path: Path) -> None:
    document = {**MINIMAL_PLAN, "traffic": {**MINIMAL_PLAN["traffic"], "protocol": "SCTP"}}
    with pytest.raises(PlanError, match="protocol 'SCTP'"):
        load_plan(write_plan(tmp_path, document))


def test_loss_above_one_hundred_percent_is_rejected(tmp_path: Path) -> None:
    cycle = {**MINIMAL_PLAN["cycles"][0], "impairment": {"loss_percent": 120}}
    with pytest.raises(PlanError, match="between 0 and 100"):
        load_plan(write_plan(tmp_path, {**MINIMAL_PLAN, "cycles": [cycle]}))


def test_total_seconds_covers_every_repetition(tmp_path: Path) -> None:
    plan = load_plan(write_plan(tmp_path, MINIMAL_PLAN))
    assert plan.total_seconds == 2 * (5 + 5)


@pytest.mark.parametrize("path", EXPERIMENT_FILES, ids=lambda path: path.stem)
def test_every_committed_experiment_plan_loads(path: Path) -> None:
    plan = load_plan(path)
    assert plan.cycles or plan.is_idle, (
        "a committed plan with traffic and no cycles would run traffic and measure no disruption"
    )


MGEN_SCRIPT_DIRECTORY = REPOSITORY_ROOT / "workloads" / "base" / "mgen" / "scripts"
MGEN_KUSTOMIZATION = REPOSITORY_ROOT / "workloads" / "base" / "mgen" / "kustomization.yaml"


def protocol_declared_by(script: Path) -> str:
    for line in script.read_text().splitlines():
        words = line.split()
        if len(words) > 3 and words[1] == "ON":
            return words[3]
    raise AssertionError(f"{script.name} never turns a flow on")


def scripts_shipped_in_the_config_map() -> set[str]:
    document = yaml.safe_load(MGEN_KUSTOMIZATION.read_text())
    generator = next(entry for entry in document["configMapGenerator"] if entry["name"] == "mgen-scripts")
    return {Path(file).name for file in generator["files"]}


@pytest.mark.parametrize("path", EXPERIMENT_FILES, ids=lambda path: path.stem)
def test_a_committed_plan_uses_a_script_of_its_own_protocol(path: Path) -> None:
    plan = load_plan(path)
    if not isinstance(plan.traffic, MgenTraffic):
        pytest.skip("only mgen traffic runs a script")

    assert plan.traffic.script in scripts_shipped_in_the_config_map(), (
        f"{plan.traffic.script} is not in the mgen-scripts ConfigMap, so the sender would "
        "wait for a script that never arrives"
    )
    assert protocol_declared_by(MGEN_SCRIPT_DIRECTORY / plan.traffic.script) == plan.traffic.protocol, (
        "the plan's protocol labels the run and filters the sender count; a script of another "
        "protocol would make the run refuse its own traffic or file it under the wrong label"
    )
