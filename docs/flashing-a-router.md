# Flashing a router

The routers are PC Engines APU2 boards with a serial console and no video. The `router` image is OpenWrt on an ext4 root. Every Ethernet port is a DHCP client, SSH accepts keys only, and root has no password on the serial console.

Every step before the install runs OpenWrt from the stick and leaves the SSD unchanged.

## Get the image

The boot test needs Docker and prints `PASSED`.

```sh
gh run list -R vuhnger/kubeedge-testbed -w build-openwrt.yaml -L 5
gh run download <run-id> -R vuhnger/kubeedge-testbed -n openwrt-router -D /tmp/router
IMAGE=$(ls /tmp/router/*.img.gz)
scripts/boot-test-router-image.sh "$IMAGE"
```

## Write the stick

This runs on macOS and asks you to type `ERASE`. The script has not written a real stick yet.

```sh
sudo scripts/write-router-stick.sh "$IMAGE"
```

## Boot the router

With the router off, plug in the stick and the serial cable, open the console, then power on.

```sh
ls /dev/cu.usbserial*
screen /dev/cu.usbserial-<id> 115200
```

The router boots the stick by itself. Leave GRUB on `OpenWrt`, not failsafe, and press Enter for a root shell.

Keep the stick in. Pulling it makes every command fail with `I/O error` until you plug it back in and power-cycle.

To use the next router, power off, move the stick and the serial cable, and power on. The stick does not need rewriting.

## Use the console

Quit `screen` with Ctrl-A then K. Ctrl-A then D only detaches, and a detached `screen` keeps the port.

If `screen` prints `[screen is terminating]`, another program holds the port. Reattach to it if it is a `screen`, otherwise `kill <pid>`.

```sh
lsof /dev/cu.usbserial-<id>
screen -d -r <pid>
```

To log the console to a file and type into it from another terminal, use this instead of `screen`:

```sh
python3 scripts/serial_console.py /dev/cu.usbserial-<id> console.log console.in
echo 'uname -a' > console.in
```

## Check the router

This prints the MAC, which tells the boards apart, and the root device. `8:18` is the stick and `8:2` is the SSD. If it says `8:2`, power-cycle, press F10 at the BIOS prompt and pick the USB entry.

```sh
cat /sys/class/net/eth0/address /proc/partitions; dmesg | grep 'Mounted root'
```

## Read the SSD

This mounts it read-only and shows its OpenWrt release, its hostname and the files in `/root`.

```sh
mkdir -p /mnt/ssd
mount -o ro,noload /dev/sda2 /mnt/ssd
grep RELEASE /mnt/ssd/etc/openwrt_release
grep hostname /mnt/ssd/etc/config/system
ls /mnt/ssd/root
umount /mnt/ssd
```

## Not tested on a router yet

### Rename the router

The routers are `replicator01`, `replicator04` and `replicator05`. Run this with the router's own name, then type `exit` and press Enter. When running from the stick, the name is saved on the stick, so set it again after moving the stick to another router.

```sh
uci set system.@system[0].hostname='<name>' && uci commit system && /etc/init.d/system reload
```

### Connect with SSH

Your key must be in `images/openwrt/files/etc/dropbear/authorized_keys` when the image is built. Plug a router port into a DHCP network the Mac can reach, read the address on the router, and connect from the Mac.

```sh
ip -br addr
ssh root@<address>
```

### Install on the SSD

Run this from the Mac. It erases the SSD, so read the SSD first and confirm the root device is `8:18`. Then power off, remove the stick and power on.

```sh
gunzip -c "$IMAGE" | ssh root@<address> 'dd of=/dev/sda bs=1M && sync'
```
