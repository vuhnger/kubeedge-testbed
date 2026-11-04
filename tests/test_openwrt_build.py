from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

BUILD_SCRIPT = Path(__file__).resolve().parents[1] / "images" / "openwrt" / "build.sh"


@pytest.mark.parametrize(
    "arguments",
    [[], ["--variant"], ["--variant", "unknown"], ["--unknown"]],
)
def test_build_refuses_anything_but_a_known_variant(arguments: list[str]) -> None:
    result = subprocess.run(
        ["bash", str(BUILD_SCRIPT), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "usage: build.sh --variant <nrec-vm|router>" in result.stderr
