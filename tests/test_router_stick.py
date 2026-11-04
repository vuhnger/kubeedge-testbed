from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

WRITE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "write-router-stick.sh"


def run_write_script(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(WRITE_SCRIPT), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


def test_requires_an_image_argument() -> None:
    result = run_write_script()

    assert result.returncode != 0
    assert "usage: write-router-stick.sh" in result.stderr


def test_stops_when_the_checksum_file_is_missing(tmp_path: Path) -> None:
    archive = tmp_path / "router.img.gz"
    archive.write_bytes(b"image")

    result = run_write_script(str(archive))

    assert result.returncode == 1
    assert "router.img.gz.sha256 is missing" in result.stderr


def test_stops_before_touching_a_disk_when_the_checksum_differs(tmp_path: Path) -> None:
    archive = tmp_path / "router.img.gz"
    archive.write_bytes(b"image")
    (tmp_path / "router.img.gz.sha256").write_text(f"{hashlib.sha256(b'other').hexdigest()}  router.img.gz\n")

    result = run_write_script(str(archive))

    assert result.returncode == 1
    assert "checksum does not match" in result.stderr
