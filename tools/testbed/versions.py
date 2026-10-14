from __future__ import annotations

from pathlib import Path

import yaml

VERSIONS_FILE_NAME = "versions.yaml"

ENVIRONMENT_VARIABLES = (
    ("OPENWRT_RELEASE", "openwrt", "release"),
    ("OPENWRT_TARGET", "openwrt", "target"),
    ("OPENWRT_IMAGEBUILDER_ARCHIVE", "openwrt", "imagebuilder_archive"),
    ("OPENWRT_IMAGEBUILDER_SHA256", "openwrt", "imagebuilder_sha256"),
    ("KUBERNETES_VERSION", "kubernetes", "version"),
    ("KUBEEDGE_VERSION", "kubeedge", "version"),
    ("EDGEMESH_VERSION", "edgemesh", "version"),
    ("FLUX_VERSION", "flux", "version"),
    ("MGEN_REF", "mgen", "ref"),
    ("REGISTRY_HOST", "registry", "host"),
    ("REGISTRY_NAMESPACE", "registry", "namespace"),
)


class VersionsError(ValueError):
    pass


def load_versions(repository_root: Path) -> dict[str, str]:
    path = repository_root / VERSIONS_FILE_NAME
    document = yaml.safe_load(path.read_text())
    if not isinstance(document, dict):
        raise VersionsError(f"{path}: expected a mapping at the top level")
    variables = {}
    for name, section, key in ENVIRONMENT_VARIABLES:
        try:
            value = document[section][key]
        except (KeyError, TypeError):
            raise VersionsError(f"{VERSIONS_FILE_NAME}: missing '{section}.{key}'") from None
        if not isinstance(value, (str, int, float)) or value == "":
            raise VersionsError(f"{VERSIONS_FILE_NAME}: '{section}.{key}' must be a non-empty scalar")
        variables[name] = str(value)
    return variables
