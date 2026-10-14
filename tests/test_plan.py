from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from orchestrator.plan import PlanError, load_plan

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENT_FILES = sorted((ROOT / "experiments").glob("*.yaml"))
MGEN_DIRECTORY = ROOT / "workloads" / "base" / "mgen"

CYCLE = {"target_node": "staging-edge-2", "hold_seconds": 5, "recover_seconds": 5}
PLAN = {
    "name": "unit",
    "environment": "staging",
    "traffic": {"script": "constant-udp.mgn", "protocol": "UDP", "duration_seconds": 60},
    "cycles": [{**CYCLE, "impairment": {"loss_percent": 100}}],
}
IDLE = {"name": "idle", "environment": "staging", "traffic": {"kind": "none"}, "baseline_seconds": 120}
PROBE = {"kind": "probe", "protocol": "TCP", "duration_seconds": 60}
CHURN = {"kind": "pod-churn", "target_node": "staging-edge-2", "recover_seconds": 30}


def load(tmp_path: Path, document: dict) -> dict:
    path = tmp_path / "unit.yaml"
    path.write_text(yaml.safe_dump(document))
    return load_plan(path)


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({**PLAN, "arm": "meshless"}, "arm 'meshless' is not one of"),
        ({**PLAN, "arms": "direct"}, "unknown top-level keys \\['arms'\\]"),
        ({**PLAN, "cycles": []}, "at least one entry under 'cycles'"),
        ({**IDLE, "baseline_seconds": 0}, "measures nothing"),
        ({**IDLE, "traffic": {"kind": "none", "script": "x.mgn"}}, "names \\['script'\\]"),
        ({**PLAN, "traffic": {"kind": "iperf"}}, "traffic kind 'iperf' is not one of"),
        ({**PLAN, "arm": "direct", "traffic": PROBE}, "runs only under the 'edgemesh' arm"),
        ({**PLAN, "traffic": {**PROBE, "script": "x.mgn"}}, "takes no 'script'"),
        ({**PLAN, "cycles": [{**CYCLE, "kind": "node-reboot"}]}, "cycle kind 'node-reboot' is not one of"),
        ({**PLAN, "traffic": {**PLAN["traffic"], "protocol": "SCTP"}}, "protocol 'SCTP'"),
        ({**PLAN, "cycles": [{**CYCLE, "impairment": {"loss_percent": 120}}]}, "between 0 and 100"),
        ({**PLAN, "cycles": [CHURN]}, "ready_timeout_seconds"),
    ],
)
def test_an_invalid_plan_is_rejected_with_a_message_that_names_the_fault(
    tmp_path: Path, document: dict, message: str
) -> None:
    with pytest.raises(PlanError, match=message):
        load(tmp_path, document)


def test_a_plan_without_an_arm_is_the_edgemesh_arm_and_a_cycle_without_a_kind_a_partition(
    tmp_path: Path,
) -> None:
    plan = load(tmp_path, PLAN)

    assert plan["arm"] == "edgemesh"
    assert plan["cycles"][0]["kind"] == "partition"


def test_idle_probe_and_pod_churn_plans_are_accepted(tmp_path: Path) -> None:
    assert load(tmp_path, IDLE)["cycles"] == []
    assert load(tmp_path, {**PLAN, "traffic": PROBE})["traffic"]["kind"] == "probe"
    churn = {**CHURN, "ready_timeout_seconds": 90}
    assert load(tmp_path, {**PLAN, "cycles": [churn]})["cycles"][0]["ready_timeout_seconds"] == 90


@pytest.mark.parametrize("path", EXPERIMENT_FILES, ids=lambda path: path.stem)
def test_a_committed_plan_loads_and_uses_a_script_of_its_own_protocol(path: Path) -> None:
    plan = load_plan(path)
    traffic = plan["traffic"]
    assert plan["cycles"] or traffic["kind"] == "none"
    if traffic["kind"] != "mgen":
        return

    generators = yaml.safe_load((MGEN_DIRECTORY / "kustomization.yaml").read_text())["configMapGenerator"]
    shipped = {
        Path(file).name for entry in generators if entry["name"] == "mgen-scripts" for file in entry["files"]
    }
    assert traffic["script"] in shipped
    lines = (MGEN_DIRECTORY / "scripts" / traffic["script"]).read_text().splitlines()
    declared = next(words[3] for words in map(str.split, lines) if len(words) > 3 and words[1] == "ON")
    assert declared == traffic["protocol"]
