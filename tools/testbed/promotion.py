from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from .diagram import EnvironmentFacts
from .topology import EDGE_ROLE, Topology

CLUSTER_DIRECTORY = Path("clusters")
EXPERIMENT_DIRECTORY = Path("experiments")
WORKFLOW_DIRECTORY = Path(".github/workflows")


class PromotionError(ValueError):
    pass


@dataclass(frozen=True)
class ImageSource:
    position: int
    workflow: str | None
    described_as: str


IMAGE_SOURCE_BY_ENVIRONMENT = {
    "staging": ImageSource(
        position=0,
        workflow="build-images",
        described_as="build-images commits sha-<commit> here",
    ),
    "exp": ImageSource(
        position=1,
        workflow="promote-to-exp",
        described_as="promote-to-exp retags the digest staging ran, as the release version",
    ),
    "lab": ImageSource(
        position=2,
        workflow=None,
        described_as="no workflow bumps this overlay, it is provisioned by hand",
    ),
}


def environment_facts(repository_root: Path, topology: Topology) -> EnvironmentFacts:
    source = _image_source_for(repository_root, topology.environment)
    return EnvironmentFacts(
        environment=topology.environment,
        edge_node_count=len(topology.nodes_with_role(EDGE_ROLE)),
        edge_node_limit=_edge_node_limit_of(topology),
        deployed_layers=_deployed_layers(repository_root, topology.environment),
        experiment_plans=_experiment_plans(repository_root, topology.environment),
        receives_images_by=source.described_as,
    )


def _in_promotion_order(facts: list[EnvironmentFacts]) -> list[EnvironmentFacts]:
    def position_of(environment: EnvironmentFacts) -> int:
        return IMAGE_SOURCE_BY_ENVIRONMENT[environment.environment].position

    return sorted(facts, key=position_of)


def promoted_by_a_workflow(facts: list[EnvironmentFacts]) -> list[EnvironmentFacts]:
    return [
        environment
        for environment in _in_promotion_order(facts)
        if IMAGE_SOURCE_BY_ENVIRONMENT[environment.environment].workflow
    ]


def _image_source_for(repository_root: Path, environment: str) -> ImageSource:
    try:
        source = IMAGE_SOURCE_BY_ENVIRONMENT[environment]
    except KeyError:
        raise PromotionError(
            f"environment '{environment}' has no entry in IMAGE_SOURCE_BY_ENVIRONMENT, so no diagram "
            "can say how it receives images; add one rather than letting the picture guess"
        ) from None

    if source.workflow and not (repository_root / WORKFLOW_DIRECTORY / f"{source.workflow}.yaml").exists():
        raise PromotionError(
            f"environment '{environment}' is described as being fed by the '{source.workflow}' "
            "workflow, but that workflow file no longer exists; the description has drifted from "
            "what the repository actually does"
        )
    return source


def _edge_node_limit_of(topology: Topology) -> int | None:
    limit = topology.cluster.get("edge_node_limit")
    return int(limit) if limit else None


def _deployed_layers(repository_root: Path, environment: str) -> tuple[str, ...]:
    kustomization = repository_root / CLUSTER_DIRECTORY / environment / "kustomization.yaml"
    if not kustomization.exists():
        return ()
    document = yaml.safe_load(kustomization.read_text()) or {}
    resources = document.get("resources") or []
    return tuple(Path(str(resource)).stem for resource in resources)


def _experiment_plans(repository_root: Path, environment: str) -> tuple[str, ...]:
    directory = repository_root / EXPERIMENT_DIRECTORY
    if not directory.is_dir():
        return ()
    return tuple(sorted(_plan_names_targeting(directory, environment)))


def _plan_names_targeting(directory: Path, environment: str) -> list[str]:
    targeting = []
    for source in sorted(directory.glob("*.yaml")):
        document = yaml.safe_load(source.read_text()) or {}
        if document.get("environment") == environment:
            targeting.append(str(document.get("name") or source.stem))
    return targeting
