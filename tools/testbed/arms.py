from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ArmShape:
    edgemesh_deployed: bool
    traffic_on_host_network: bool


ARM_SHAPES: dict[str, ArmShape] = {
    "edgemesh": ArmShape(edgemesh_deployed=True, traffic_on_host_network=False),
    "direct": ArmShape(edgemesh_deployed=True, traffic_on_host_network=True),
    "platform-less": ArmShape(edgemesh_deployed=False, traffic_on_host_network=True),
}

SUPPORTED_ARMS = tuple(ARM_SHAPES)
DEFAULT_ARM = "edgemesh"


def shape_of(arm: str) -> ArmShape:
    if arm not in ARM_SHAPES:
        raise KeyError(f"arm '{arm}' is not one of {SUPPORTED_ARMS}")
    return ARM_SHAPES[arm]
