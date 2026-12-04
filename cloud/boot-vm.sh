#!/bin/sh
set -eu

[ "$#" -le 1 ] || { echo "usage: cloud/boot-vm.sh [ethernet interface of the Mac]" >&2; exit 2; }

repo="$(cd "$(dirname "$0")/.." && pwd)"
firmware_dir=/opt/homebrew/share/qemu
vm_dir="${HOME}/.local/share/kubeedge-testbed"
mkdir -p "${vm_dir}"
cd "${vm_dir}"

if [ ! -f disk.qcow2 ]; then
	debian_build="$(yq '.debian.build' "${repo}/versions.yaml")"
	curl -sfL -o debian.qcow2 \
		"https://cloud.debian.org/images/cloud/trixie/${debian_build}/debian-13-generic-arm64-${debian_build}.qcow2"
	echo "$(yq '.debian.sha512' "${repo}/versions.yaml")  debian.qcow2" | shasum -a 512 -c > /dev/null
	cp "${firmware_dir}/edk2-arm-vars.fd" firmware-vars.fd
	rm -rf seed
	mkdir seed
	cat > seed/meta-data <<EOF
instance-id: cloud
local-hostname: cloud
EOF
	cat > seed/user-data <<EOF
#!/bin/sh
install -d -m 700 /root/.ssh
echo '$(cat "${repo}/router/files/etc/dropbear/authorized_keys")' > /root/.ssh/authorized_keys
EOF
	cat > seed/network-config <<EOF
version: 2
ethernets:
  nat0:
    match:
      macaddress: "52:54:00:00:00:01"
    set-name: nat0
    dhcp4: true
  testbed0:
    match:
      macaddress: "52:54:00:00:00:02"
    set-name: testbed0
    addresses: [10.10.0.10/24]
EOF
	hdiutil makehybrid -quiet -iso -joliet -default-volume-name cidata -o seed.iso seed
	qemu-img create -q -f qcow2 -F qcow2 -b debian.qcow2 disk.qcow2 64G
fi

if [ "$#" -eq 1 ]; then
	set -- sudo env OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES qemu-system-aarch64 -netdev "vmnet-bridged,id=testbed,ifname=$1"
else
	set -- qemu-system-aarch64 -netdev hubport,id=testbed,hubid=0
fi
"$@" \
	-machine virt -accel hvf -cpu host -smp 4 -m 8192 \
	-drive "if=pflash,format=raw,readonly=on,file=${firmware_dir}/edk2-aarch64-code.fd" \
	-drive if=pflash,format=raw,file=firmware-vars.fd \
	-drive if=virtio,format=qcow2,file=disk.qcow2 \
	-drive if=virtio,format=raw,readonly=on,file=seed.iso \
	-netdev user,id=nat,hostfwd=tcp:127.0.0.1:2200-:22,hostfwd=tcp:127.0.0.1:3300-:3000 \
	-device virtio-net-pci,netdev=nat,mac=52:54:00:00:00:01 \
	-device virtio-net-pci,netdev=testbed,mac=52:54:00:00:00:02 \
	-display none -serial none -monitor none -daemonize
