from __future__ import annotations

import importlib.util
import os
import select
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "serial_console.py"
TIMEOUT_SECONDS = 10


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("serial_console", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def read_bytes(descriptor: int, count: int) -> bytes:
    received = b""
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while len(received) < count and time.monotonic() < deadline:
        ready, _, _ = select.select([descriptor], [], [], 1)
        if ready:
            received += os.read(descriptor, count - len(received))
    return received


def test_read_available_returns_nothing_when_another_reader_took_the_bytes() -> None:
    read_end, write_end = os.pipe()
    os.set_blocking(read_end, False)
    try:
        assert load_script().read_available(read_end) == b""
    finally:
        os.close(read_end)
        os.close(write_end)


def test_logs_the_console_and_types_the_input_file(tmp_path: Path) -> None:
    controller, device = os.openpty()
    log = tmp_path / "console.log"
    commands = tmp_path / "console.in"
    process = subprocess.Popen([sys.executable, str(SCRIPT), os.ttyname(device), str(log), str(commands)])
    try:
        wait_until(commands.exists)
        os.write(controller, b"login:")
        wait_until(lambda: log.exists() and b"login:" in log.read_bytes())

        commands.write_text("ls\n")

        assert read_bytes(controller, 3) == b"ls\r"
    finally:
        process.kill()
        process.wait()
        os.close(controller)
        os.close(device)
