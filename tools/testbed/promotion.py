from __future__ import annotations

from pathlib import Path

import yaml

from .diagram import EnvironmentFacts
from .topology import EDGE_ROLE, Topology


class PromotionError(ValueError):
    pass


IMAGE_SOURCE_BY_ENVIRONMENT = {
    "staging": (0, "build-images", "build-images commits sha-<commit> here"),
    "exp": (1, "promote-to-exp", "promote-to-exp retags the digest staging ran, as the release version"),
    "lab": (2, None, "no workflow bumps this overlay, it is provisioned by hand"),
}


def environment_facts(repository_root: Path, topology: Topology) -> EnvironmentFacts:
    return EnvironmentFacts(
        environment=topology.environment,
        edge_node_count=len(topology.nodes_with_role(EDGE_ROLE)),
        edge_node_limit=_edge_node_limit_of(topology),
        deployed_layers=_deployed_layers(repository_root, topology.environment),
        experiment_plans=_experiment_plans(repository_root, topology.environment),
        receives_images_by=_described_image_source(repository_root, topology.environment),
    )


def promoted_by_a_workflow(facts: list[EnvironmentFacts]) -> list[EnvironmentFacts]:
    promoted = [fact for fact in facts if IMAGE_SOURCE_BY_ENVIRONMENT[fact.environment][1]]
    return sorted(promoted, key=lambda fact: IMAGE_SOURCE_BY_ENVIRONMENT[fact.environment][0])


def _described_image_source(repository_root: Path, environment: str) -> str:
    try:
        _, workflow, described_as = IMAGE_SOURCE_BY_ENVIRONMENT[environment]
    except KeyError:
        raise PromotionError(
            f"environment '{environment}' has no entry in IMAGE_SOURCE_BY_ENVIRONMENT, so no diagram "
            "can say how it receives images; add one rather than letting the picture guess"
        ) from None

    if workflow and not (repository_root / ".github/workflows" / f"{workflow}.yaml").exists():
        raise PromotionError(
            f"environment '{environment}' is described as being fed by the '{workflow}' "
            "workflow, but that workflow file no longer exists; the description has drifted from "
            "what the repository actually does"
        )
    return described_as


def _edge_node_limit_of(topology: Topology) -> int | None:
    limit = topology.cluster.get("edge_node_limit")
    return int(limit) if limit else None


def _deployed_layers(repository_root: Path, environment: str) -> tuple[str, ...]:
    kustomization = repository_root / "clusters" / environment / "kustomization.yaml"
    if not kustomization.exists():
        return ()
    document = yaml.safe_load(kustomization.read_text()) or {}
    resources = document.get("resources") or []
    return tuple(Path(str(resource)).stem for resource in resources)


def _experiment_plans(repository_root: Path, environment: str) -> tuple[str, ...]:
    plans = []
    for source in (repository_root / "experiments").glob("*.yaml"):
        document = yaml.safe_load(source.read_text()) or {}
        if document.get("environment") == environment:
            plans.append(str(document.get("name") or source.stem))
    return tuple(sorted(plans))
