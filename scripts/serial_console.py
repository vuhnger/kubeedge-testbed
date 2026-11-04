from __future__ import annotations

import argparse
import os
import select
import termios
import tty
from pathlib import Path

F10_KEY = b"\x1b[21~"
F10_PROMPT = b"F10"
RECENT_BYTES = 4096
SECONDS_BETWEEN_INPUT_BYTES = 0.005
READ_BYTES = 65536


def open_port(path: str) -> int:
    port = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    tty.setraw(port)
    attributes = termios.tcgetattr(port)
    attributes[2] &= ~(termios.PARENB | termios.CSTOPB | termios.CRTSCTS)
    attributes[2] |= termios.CS8 | termios.CLOCAL | termios.CREAD
    attributes[4] = termios.B115200
    attributes[5] = termios.B115200
    termios.tcsetattr(port, termios.TCSANOW, attributes)
    return port


def open_input(path: Path) -> int:
    if not path.exists():
        os.mkfifo(path)
    return os.open(path, os.O_RDWR | os.O_NONBLOCK)


def read_available(port: int) -> bytes:
    try:
        return os.read(port, READ_BYTES)
    except BlockingIOError:
        return b""


def run(port: int, commands: int, log_path: Path, open_boot_menu: bool) -> None:
    recent = b""
    pending = bytearray()
    boot_menu_pending = open_boot_menu
    with log_path.open("ab", buffering=0) as log:
        while True:
            timeout = SECONDS_BETWEEN_INPUT_BYTES if pending else None
            ready, _, _ = select.select([port, commands], [], [], timeout)
            if port in ready:
                data = read_available(port)
                log.write(data)
                recent = (recent + data)[-RECENT_BYTES:]
                if boot_menu_pending and F10_PROMPT in recent:
                    os.write(port, F10_KEY)
                    boot_menu_pending = False
            if commands in ready:
                pending += os.read(commands, READ_BYTES).replace(b"\n", b"\r")
            if pending and not ready:
                os.write(port, bytes([pending.pop(0)]))


def main() -> None:
    parser = argparse.ArgumentParser(description="Log an APU2 serial console and feed it input from a FIFO.")
    parser.add_argument("port", help="for example /dev/cu.usbserial-2120")
    parser.add_argument("log", type=Path, help="file that receives everything the router prints")
    parser.add_argument("input", type=Path, help="FIFO whose bytes are typed into the console")
    parser.add_argument("--open-boot-menu", action="store_true", help="press F10 when the BIOS offers it")
    arguments = parser.parse_args()
    run(open_port(arguments.port), open_input(arguments.input), arguments.log, arguments.open_boot_menu)


if __name__ == "__main__":
    main()
