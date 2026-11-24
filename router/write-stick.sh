#!/bin/sh
set -eu

fail() { echo "$*" >&2; exit 1; }

[ "$#" -eq 1 ] || fail "usage: router/write-stick.sh <macOS disk name such as disk4>"
disk="${1#/dev/}"

disk_info="$(diskutil info "${disk}")" || fail "no disk named ${disk}"
echo "${disk_info}" | grep -Eq "Protocol: +USB" || fail "${disk} is not a USB disk"
echo "${disk_info}" | grep -Eq "Device Location: +External" || fail "${disk} is not an external disk"

main_commit="$(gh api 'repos/{owner}/{repo}/commits/main' --jq .sha)"
run_id="$(gh run list --workflow build-openwrt.yaml --commit "${main_commit}" --event push --status success --limit 1 --json databaseId --jq '.[0].databaseId')"
[ -n "${run_id}" ] || fail "no successful build-openwrt run for main at ${main_commit}, wait for it or check Actions"

download_dir="$(mktemp -d)"
gh run download "${run_id}" --name openwrt-router --dir "${download_dir}"
cd "${download_dir}"
shasum -a 256 -c ./*.img.gz.sha256

echo "writing $(ls ./*.img.gz) from run ${run_id} to /dev/${disk}, erasing it"
diskutil unmountDisk "/dev/${disk}"
gzip -dc ./*.img.gz | sudo dd of="/dev/r${disk}" bs=4m
sync
diskutil eject "/dev/${disk}"
