#!/usr/bin/env bash
set -euo pipefail

REPOSITORY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
IMAGE_DIRECTORY="${REPOSITORY_ROOT}/images/openwrt"
WORK_DIRECTORY="${IMAGE_DIRECTORY}/.build"
OUTPUT_DIRECTORY="${IMAGE_DIRECTORY}/out"
DOWNLOAD_TIMEOUT_SECONDS=600
ROOTFS_PARTSIZE_MB=2048

usage() {
  echo "usage: build.sh --variant <nrec-vm|router>" >&2
  exit 2
}

VARIANT=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --variant) VARIANT="${2:-}"; shift 2 ;;
    *) usage ;;
  esac
done
[[ -n "${VARIANT}" ]] || usage

eval "$(cd "${REPOSITORY_ROOT}" && uv run python -m testbed versions)"

case "${VARIANT}" in
  nrec-vm)
    IMAGEBUILDER_OUTPUT="openwrt-${OPENWRT_RELEASE}-x86-64-generic-ext4-combined-efi.img.gz"
    PUBLISHED_ARTIFACT="openwrt-${OPENWRT_RELEASE}-x86-64-nrec.qcow2"
    CONVERT_TO_QCOW2="yes"
    ;;
  router)
    IMAGEBUILDER_OUTPUT="openwrt-${OPENWRT_RELEASE}-x86-64-generic-squashfs-combined-efi.img.gz"
    PUBLISHED_ARTIFACT="openwrt-${OPENWRT_RELEASE}-x86-64-router.img.gz"
    CONVERT_TO_QCOW2="no"
    ;;
  *) usage ;;
esac

RELEASE_BASE_URL="https://downloads.openwrt.org/releases/${OPENWRT_RELEASE}/targets/${OPENWRT_TARGET}"
ARCHIVE_PATH="${WORK_DIRECTORY}/${OPENWRT_IMAGEBUILDER_ARCHIVE}"

mkdir -p "${WORK_DIRECTORY}" "${OUTPUT_DIRECTORY}"

if [[ ! -f "${ARCHIVE_PATH}" ]]; then
  curl --fail --silent --show-error --location \
    --retry 5 --retry-delay 5 --retry-all-errors \
    --max-time "${DOWNLOAD_TIMEOUT_SECONDS}" \
    --output "${ARCHIVE_PATH}" \
    "${RELEASE_BASE_URL}/${OPENWRT_IMAGEBUILDER_ARCHIVE}"
fi

echo "${OPENWRT_IMAGEBUILDER_SHA256}  ${ARCHIVE_PATH}" | sha256sum --check --status

IMAGEBUILDER_DIRECTORY="${WORK_DIRECTORY}/${OPENWRT_IMAGEBUILDER_ARCHIVE%.tar.zst}"
if [[ ! -d "${IMAGEBUILDER_DIRECTORY}" ]]; then
  tar --use-compress-program=unzstd --extract --file "${ARCHIVE_PATH}" --directory "${WORK_DIRECTORY}"
fi

PACKAGES="$(tr '\n' ' ' < "${IMAGE_DIRECTORY}/packages.txt")"

OVERLAY_DIRECTORY="${WORK_DIRECTORY}/files"
rm -rf "${OVERLAY_DIRECTORY}"
cp -r "${IMAGE_DIRECTORY}/files" "${OVERLAY_DIRECTORY}"

if [[ -n "${KUBEEDGE_BINARY_DIR:-}" ]]; then
  for binary in edgecore keadm; do
    source_path="${KUBEEDGE_BINARY_DIR}/${binary}"
    if [[ ! -f "${source_path}" ]]; then
      echo "KUBEEDGE_BINARY_DIR is set but ${source_path} is missing" >&2
      exit 1
    fi
    install -D -m 0755 "${source_path}" "${OVERLAY_DIRECTORY}/usr/local/bin/${binary}"
  done
  echo "baked edgecore and keadm into the image from ${KUBEEDGE_BINARY_DIR}"
else
  echo "KUBEEDGE_BINARY_DIR is not set; the image will ship without edgecore" >&2
fi

make --directory "${IMAGEBUILDER_DIRECTORY}" image \
  PROFILE="generic" \
  PACKAGES="${PACKAGES}" \
  FILES="${OVERLAY_DIRECTORY}" \
  ROOTFS_PARTSIZE="${ROOTFS_PARTSIZE_MB}" \
  BIN_DIR="${WORK_DIRECTORY}/bin"

BUILT_IMAGE="${WORK_DIRECTORY}/bin/${IMAGEBUILDER_OUTPUT}"
if [[ ! -f "${BUILT_IMAGE}" ]]; then
  echo "ImageBuilder did not produce ${IMAGEBUILDER_OUTPUT}" >&2
  ls -1 "${WORK_DIRECTORY}/bin" >&2
  exit 1
fi

if [[ "${CONVERT_TO_QCOW2}" == "yes" ]]; then
  RAW_IMAGE="${WORK_DIRECTORY}/${PUBLISHED_ARTIFACT%.qcow2}.img"
  gunzip --stdout "${BUILT_IMAGE}" > "${RAW_IMAGE}"
  qemu-img convert -f raw -O qcow2 "${RAW_IMAGE}" "${OUTPUT_DIRECTORY}/${PUBLISHED_ARTIFACT}"
  rm -f "${RAW_IMAGE}"
else
  cp "${BUILT_IMAGE}" "${OUTPUT_DIRECTORY}/${PUBLISHED_ARTIFACT}"
fi

sha256sum "${OUTPUT_DIRECTORY}/${PUBLISHED_ARTIFACT}" > "${OUTPUT_DIRECTORY}/${PUBLISHED_ARTIFACT}.sha256"
echo "built ${OUTPUT_DIRECTORY}/${PUBLISHED_ARTIFACT}"
