#!/usr/bin/env bash
set -euo pipefail

REPOSITORY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
IMAGE_DIRECTORY="${REPOSITORY_ROOT}/images/openwrt"
WORK_DIRECTORY="${IMAGE_DIRECTORY}/.build"
OUTPUT_DIRECTORY="${IMAGE_DIRECTORY}/out"

usage() {
  echo "usage: build.sh --variant <nrec-vm|router>" >&2
  exit 2
}

[[ "${1:-}" == "--variant" && -n "${2:-}" ]] || usage
VARIANT="$2"

eval "$(cd "${REPOSITORY_ROOT}" && uv run python -m testbed versions)"

case "${VARIANT}" in
  nrec-vm)
    IMAGEBUILDER_OUTPUT="openwrt-${OPENWRT_RELEASE}-x86-64-generic-ext4-combined-efi.img.gz"
    PUBLISHED_ARTIFACT="openwrt-${OPENWRT_RELEASE}-x86-64-nrec.qcow2"
    ;;
  router)
    IMAGEBUILDER_OUTPUT="openwrt-${OPENWRT_RELEASE}-x86-64-generic-ext4-combined.img.gz"
    PUBLISHED_ARTIFACT="openwrt-${OPENWRT_RELEASE}-x86-64-router.img.gz"
    ;;
  *) usage ;;
esac

RELEASE_BASE_URL="https://downloads.openwrt.org/releases/${OPENWRT_RELEASE}/targets/${OPENWRT_TARGET}"
ARCHIVE_PATH="${WORK_DIRECTORY}/${OPENWRT_IMAGEBUILDER_ARCHIVE}"

mkdir -p "${WORK_DIRECTORY}" "${OUTPUT_DIRECTORY}"

if [[ ! -f "${ARCHIVE_PATH}" ]]; then
  curl --fail --silent --show-error --location \
    --retry 5 --retry-delay 5 --retry-all-errors \
    --max-time 600 \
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
  install -D -m 0755 "${KUBEEDGE_BINARY_DIR}/edgecore" "${OVERLAY_DIRECTORY}/usr/local/bin/edgecore"
  echo "baked edgecore into the image from ${KUBEEDGE_BINARY_DIR}"
else
  echo "KUBEEDGE_BINARY_DIR is not set; the image will ship without edgecore" >&2
fi

make --directory "${IMAGEBUILDER_DIRECTORY}" image \
  PROFILE="generic" \
  PACKAGES="${PACKAGES}" \
  FILES="${OVERLAY_DIRECTORY}" \
  ROOTFS_PARTSIZE=2048 \
  BIN_DIR="${WORK_DIRECTORY}/bin"

BUILT_IMAGE="${WORK_DIRECTORY}/bin/${IMAGEBUILDER_OUTPUT}"
if [[ "${VARIANT}" == "nrec-vm" ]]; then
  RAW_IMAGE="${WORK_DIRECTORY}/${PUBLISHED_ARTIFACT%.qcow2}.img"
  gunzip --stdout "${BUILT_IMAGE}" > "${RAW_IMAGE}"
  qemu-img convert -f raw -O qcow2 "${RAW_IMAGE}" "${OUTPUT_DIRECTORY}/${PUBLISHED_ARTIFACT}"
  rm -f "${RAW_IMAGE}"
else
  cp "${BUILT_IMAGE}" "${OUTPUT_DIRECTORY}/${PUBLISHED_ARTIFACT}"
fi

sha256sum "${OUTPUT_DIRECTORY}/${PUBLISHED_ARTIFACT}" > "${OUTPUT_DIRECTORY}/${PUBLISHED_ARTIFACT}.sha256"
echo "built ${OUTPUT_DIRECTORY}/${PUBLISHED_ARTIFACT}"
