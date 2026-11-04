#!/usr/bin/env bash
set -euo pipefail

IMAGE_ARCHIVE="${1:?usage: write-router-stick.sh path/to/openwrt-router.img.gz}"
BLOCK_BYTES=524288

fail() {
  echo "stopped: $1" >&2
  exit 1
}

digest_of() {
  openssl dgst -sha256 -r | cut -d" " -f1
}

[[ -f "${IMAGE_ARCHIVE}.sha256" ]] || fail "${IMAGE_ARCHIVE}.sha256 is missing"
PUBLISHED_DIGEST="$(cut -d" " -f1 "${IMAGE_ARCHIVE}.sha256")"
[[ "$(digest_of < "${IMAGE_ARCHIVE}")" == "${PUBLISHED_DIGEST}" ]] || fail "the image archive checksum does not match"
[[ "$(id -u)" == "0" ]] || fail "run with sudo"

WORK_DIRECTORY="$(mktemp -d)"
trap 'rm -rf "${WORK_DIRECTORY}"' EXIT
IMAGE="${WORK_DIRECTORY}/router.img"
gzip -dc "${IMAGE_ARCHIVE}" > "${IMAGE}"
IMAGE_BYTES="$(wc -c < "${IMAGE}" | tr -d " ")"
IMAGE_DIGEST="$(digest_of < "${IMAGE}")"
(( IMAGE_BYTES % BLOCK_BYTES == 0 )) || fail "the image is not a whole number of ${BLOCK_BYTES} byte blocks"

DISK="$(diskutil list external physical | awk '/^\/dev\/disk/ {print $1}')"
[[ -n "${DISK}" ]] || fail "no external disk found"
[[ "$(printf '%s\n' "${DISK}" | wc -l | tr -d " ")" == "1" ]] || fail "more than one external disk: ${DISK}"
RAW_DISK="/dev/r${DISK#/dev/}"

DISK_INFO="$(diskutil info "${DISK}")"
printf '%s\n' "${DISK_INFO}" | grep -Eq 'Protocol: +USB' || fail "${DISK} is not a USB disk"
DISK_BYTES="$(printf '%s\n' "${DISK_INFO}" | sed -nE 's/.*Disk Size:.*\(([0-9]+) Bytes\).*/\1/p')"
(( DISK_BYTES >= IMAGE_BYTES )) || fail "${DISK} is smaller than the image"

echo "target: ${DISK}, ${DISK_BYTES} bytes, USB"
echo "text found in its first 64 MiB:"
dd if="${RAW_DISK}" bs=1m count=64 2>/dev/null | LC_ALL=C strings -n 8 | head -15
printf 'Type ERASE to overwrite %s: ' "${DISK}"
read -r ANSWER
[[ "${ANSWER}" == "ERASE" ]] || fail "not confirmed, nothing written"

diskutil unmountDisk "${DISK}"
dd if="${IMAGE}" of="${RAW_DISK}" bs="${BLOCK_BYTES}"
sync

WRITTEN_DIGEST="$(dd if="${RAW_DISK}" bs="${BLOCK_BYTES}" count=$((IMAGE_BYTES / BLOCK_BYTES)) 2>/dev/null | digest_of)"
[[ "${WRITTEN_DIGEST}" == "${IMAGE_DIGEST}" ]] || fail "read-back ${WRITTEN_DIGEST} does not match ${IMAGE_DIGEST}"

diskutil eject "${DISK}"
echo "written and verified: ${WRITTEN_DIGEST}"
