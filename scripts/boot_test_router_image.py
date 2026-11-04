from __future__ import annotations

import os
import re
import select
import subprocess
import sys
import time

BOOT_TIMEOUT_SECONDS = 900
CHECKS_TIMEOUT_SECONDS = 120
SETTLE_SECONDS = 60
SSH_PORT = "2222"
READY_TEXT = "Please press Enter to activate this console"
SHELL_PROMPT = "root@OpenWrt"
SHELL_TIMEOUT_SECONDS = 30
END_MARKER = "END-OF-CHECKS"
READ_BYTES = 65536
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

CONSOLE_COMMANDS = [
    "grep ' / ' /proc/mounts",
    "echo edgecore-$(ls /usr/local/bin/edgecore | wc -l)",
    "uci show dropbear | grep -i auth",
    "uci show network | grep proto",
    f"echo {END_MARKER}",
]
EXPECTED_CONSOLE_TEXT = [
    "/dev/root / ext4 rw",
    "edgecore-1",
    "PasswordAuth='off'",
    "RootPasswordAuth='off'",
    "network.mgmt0.proto='dhcp'",
]
EXPECTED_SSH_TEXT = "Authentications that can continue: publickey"


def start_from_usb_under_seabios(image: str) -> subprocess.Popen[bytes]:
    machine = ["-machine", "pc", "-cpu", "max", "-smp", "2", "-m", "2048", "-nographic", "-no-reboot"]
    stick = [
        "-drive",
        f"if=none,id=stick,format=raw,file={image}",
        "-device",
        "qemu-xhci,id=xhci",
        "-device",
        "usb-storage,bus=xhci.0,drive=stick,bootindex=1",
    ]
    network = [
        "-netdev",
        f"user,id=n0,hostfwd=tcp:127.0.0.1:{SSH_PORT}-:22",
        "-device",
        "e1000,netdev=n0",
    ]
    return subprocess.Popen(
        ["qemu-system-x86_64", *machine, *stick, *network],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def read_for(process: subprocess.Popen[bytes], seconds: int, until: str | None = None) -> str:
    received = ""
    deadline = time.time() + seconds
    while time.time() < deadline:
        ready, _, _ = select.select([process.stdout], [], [], 1)
        if ready:
            received += os.read(process.stdout.fileno(), READ_BYTES).decode("utf-8", "replace")
        if until is not None and until in received:
            break
    return ANSI_ESCAPE.sub("", received)


def type_line(process: subprocess.Popen[bytes], line: str) -> None:
    process.stdin.write(f"{line}\n".encode())
    process.stdin.flush()


def ssh_negotiation() -> str:
    options = [
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "PreferredAuthentications=password",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=20",
    ]
    return subprocess.run(
        ["ssh", "-v", "-p", SSH_PORT, *options, "root@127.0.0.1", "true"],
        capture_output=True,
        text=True,
        check=False,
    ).stderr


def main() -> int:
    process = start_from_usb_under_seabios(sys.argv[1])
    try:
        boot_log = read_for(process, BOOT_TIMEOUT_SECONDS, READY_TEXT)
        if READY_TEXT not in boot_log:
            print(boot_log[-3000:])
            print("FAILED: the image never reached the console")
            return 1
        read_for(process, SETTLE_SECONDS)
        ssh_log = ssh_negotiation()
        type_line(process, "")
        read_for(process, SHELL_TIMEOUT_SECONDS, SHELL_PROMPT)
        for command in CONSOLE_COMMANDS:
            type_line(process, command)
        console_text = read_for(process, CHECKS_TIMEOUT_SECONDS, f"\n{END_MARKER}")
    finally:
        process.kill()

    missing = [text for text in EXPECTED_CONSOLE_TEXT if text not in console_text]
    if EXPECTED_SSH_TEXT not in ssh_log:
        missing.append(EXPECTED_SSH_TEXT)
    print(console_text[-1500:])
    if missing:
        print(f"FAILED: missing {missing}")
        return 1
    print("PASSED: booted from USB under SeaBIOS, ext4 root, edgecore present, key-only SSH")
    return 0


if __name__ == "__main__":
    sys.exit(main())
