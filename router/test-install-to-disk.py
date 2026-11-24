import gzip
import os
import shutil
import subprocess
import sys
import tempfile
import time

BOOT_TIMEOUT_SECONDS = 1800
PROMPT = b"root@"
CONSOLE_READY = b"Please press Enter to activate this console."
ROOT_DEVICE_COMMAND = (
    'readlink -f "/sys/dev/block/$(awk \'$5 == "/" { device = $3 } END { print device }\' /proc/self/mountinfo)"'
)


class Router:
    def __init__(self, disk_path, stick_path=None):
        command = [
            "qemu-system-x86_64",
            "-accel", "kvm",
            "-accel", "tcg",
            "-m", "512",
            "-display", "none",
            "-monitor", "none",
            "-serial", "stdio",
            "-no-reboot",
            "-device", "ahci,id=ahci",
            "-drive", f"file={disk_path},if=none,id=disk,format=raw",
            "-device", "ide-hd,drive=disk,bus=ahci.0,bootindex=1",
        ]
        if stick_path:
            command += [
                "-device", "qemu-xhci",
                "-drive", f"file={stick_path},if=none,id=stick,format=raw",
                "-device", "usb-storage,drive=stick,bootindex=0",
            ]
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        os.set_blocking(self.process.stdout.fileno(), False)
        self.output = b""

    def read_until(self, pattern, timeout=BOOT_TIMEOUT_SECONDS):
        deadline = time.monotonic() + timeout
        while pattern not in self.output:
            if time.monotonic() > deadline:
                raise TimeoutError(f"no {pattern!r} in console output:\n{self.output[-3000:].decode(errors='replace')}")
            if self.process.poll() is not None and pattern not in self.output:
                self.output += self.process.stdout.read() or b""
                if pattern in self.output:
                    break
                raise RuntimeError(f"QEMU exited before {pattern!r}:\n{self.output[-3000:].decode(errors='replace')}")
            chunk = self.process.stdout.read()
            if chunk:
                sys.stdout.buffer.write(chunk)
                sys.stdout.flush()
                self.output += chunk
            else:
                time.sleep(0.2)
        end = self.output.index(pattern) + len(pattern)
        found, self.output = self.output[:end], self.output[end:]
        return found

    def log_in(self):
        self.read_until(CONSOLE_READY)
        time.sleep(5)
        self.send("")
        self.read_until(PROMPT)

    def send(self, line):
        self.process.stdin.write(line.encode() + b"\n")
        self.process.stdin.flush()

    def run(self, command, timeout=600):
        marker = f"exit-{time.monotonic_ns()}="
        self.send(f'{command}; echo "ex""{marker[2:]}$?"')
        output = self.read_until(marker.encode(), timeout)
        exit_code = int(self.read_until(b"\n", timeout).strip())
        return output, exit_code

    def wait_for_exit(self, timeout):
        self.process.wait(timeout)


def create_disks(image_path, work_dir):
    stick_path = os.path.join(work_dir, "stick.img")
    disk_path = os.path.join(work_dir, "disk.img")
    with gzip.open(image_path, "rb") as image, open(stick_path, "wb") as stick:
        shutil.copyfileobj(image, stick)
    with open(disk_path, "wb") as disk:
        disk.truncate(4 * 1024**3)
    return stick_path, disk_path


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: test-install-to-disk.py <openwrt router .img.gz>")
    with tempfile.TemporaryDirectory() as work_dir:
        stick_path, disk_path = create_disks(sys.argv[1], work_dir)

        router = Router(disk_path, stick_path)
        router.log_in()
        join_output, join_exit_code = router.run("join-testbed 1 36 key token")
        assert b"/ is on the USB stick" in join_output and join_exit_code == 1, "join-testbed ran from the stick"
        router.send("install-to-disk")
        router.read_until(b"the router powers off now", timeout=1800)
        router.wait_for_exit(timeout=300)

        router = Router(disk_path)
        router.log_in()
        root_device, _ = router.run(ROOT_DEVICE_COMMAND)
        assert b"/usb" not in root_device and b"/ata" in root_device, f"root is not on the internal disk: {root_device!r}"
        _, host_key_exit_code = router.run("ls /etc/dropbear/dropbear_ed25519_host_key")
        assert host_key_exit_code == 0, "dropbear made no new host key"
        router.send("poweroff")
        router.wait_for_exit(timeout=300)
    print("\ninstall-to-disk test passed")


if __name__ == "__main__":
    main()
