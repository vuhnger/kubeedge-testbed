from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

VERSIONS_FILE_NAME = "versions.yaml"


class VersionsError(ValueError):
    pass


@dataclass(frozen=True)
class Versions:
    values: Mapping[str, Any]

    def openwrt_release(self) -> str:
        return self._require("openwrt", "release")

    def openwrt_imagebuilder_archive(self) -> str:
        return self._require("openwrt", "imagebuilder_archive")

    def openwrt_imagebuilder_sha256(self) -> str:
        return self._require("openwrt", "imagebuilder_sha256")

    def openwrt_target(self) -> str:
        return self._require("openwrt", "target")

    def as_environment_variables(self) -> dict[str, str]:
        return {
            "OPENWRT_RELEASE": self.openwrt_release(),
            "OPENWRT_TARGET": self.openwrt_target(),
            "OPENWRT_IMAGEBUILDER_ARCHIVE": self.openwrt_imagebuilder_archive(),
            "OPENWRT_IMAGEBUILDER_SHA256": self.openwrt_imagebuilder_sha256(),
            "KUBERNETES_VERSION": self._require("kubernetes", "version"),
            "KUBEEDGE_VERSION": self._require("kubeedge", "version"),
            "EDGEMESH_VERSION": self._require("edgemesh", "version"),
            "FLUX_VERSION": self._require("flux", "version"),
            "MGEN_REF": self._require("mgen", "ref"),
            "REGISTRY_HOST": self._require("registry", "host"),
            "REGISTRY_NAMESPACE": self._require("registry", "namespace"),
        }

    def _require(self, section: str, key: str) -> str:
        try:
            value = self.values[section][key]
        except (KeyError, TypeError):
            raise VersionsError(f"{VERSIONS_FILE_NAME}: missing '{section}.{key}'") from None
        if not isinstance(value, (str, int, float)) or value == "":
            raise VersionsError(f"{VERSIONS_FILE_NAME}: '{section}.{key}' must be a non-empty scalar")
        return str(value)


def load_versions(repository_root: Path) -> Versions:
    path = repository_root / VERSIONS_FILE_NAME
    document = yaml.safe_load(path.read_text())
    if not isinstance(document, dict):
        raise VersionsError(f"{path}: expected a mapping at the top level")
    return Versions(values=document)
