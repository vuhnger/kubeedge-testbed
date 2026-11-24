#!/bin/sh
set -eu

fail() { echo "$*" >&2; exit 1; }

[ "$#" -eq 1 ] || fail "usage: router/write-stick.sh <macOS disk name such as disk4>"
disk="${1#/dev/}"

disk_info="$(diskutil info "${disk}")" || fail "no disk named ${disk}"
echo "${disk_info}" | grep -Eq "Protocol: +USB" || fail "${disk} is not a USB disk"
echo "${disk_info}" | grep -Eq "Device Location: +External" || fail "${disk} is not an external disk"

release_tag="$(gh release list --json tagName --jq '[.[] | select(.tagName | startswith("router-"))][0].tagName // empty')"
[ -n "${release_tag}" ] || fail "no router release found"

download_dir="$(mktemp -d)"
gh release download "${release_tag}" --pattern 'openwrt-*-router.img.gz*' --dir "${download_dir}"
cd "${download_dir}"
shasum -a 256 -c ./*.img.gz.sha256

echo "writing $(ls ./*.img.gz) from release ${release_tag} to /dev/${disk}, erasing it"
diskutil unmountDisk "/dev/${disk}"
gzip -dc ./*.img.gz | sudo dd of="/dev/r${disk}" bs=4m
sync
diskutil eject "/dev/${disk}"
