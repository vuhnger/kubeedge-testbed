#!/usr/bin/env bash
set -euo pipefail

REPOSITORY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
QCOW2_PATH="${1:?usage: publish-openwrt-image.sh path/to/image.qcow2}"
CLOUD="${OPENSTACK_CLOUD:-nrec}"

eval "$(cd "${REPOSITORY_ROOT}" && uv run python -m testbed versions)"

digest_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | cut -d' ' -f1
  else
    shasum -a 256 "$1" | cut -d' ' -f1
  fi
}

IMAGE_DIGEST="$(digest_of "${QCOW2_PATH}")"
IMAGE_NAME="openwrt-${OPENWRT_RELEASE}-${OPENWRT_TARGET//\//-}-${IMAGE_DIGEST:0:12}"

if openstack --os-cloud "${CLOUD}" image show "${IMAGE_NAME}" >/dev/null 2>&1; then
  echo "${IMAGE_NAME} already published"
else
  openstack --os-cloud "${CLOUD}" image create "${IMAGE_NAME}" \
    --disk-format qcow2 \
    --container-format bare \
    --file "${QCOW2_PATH}" \
    --private \
    --property hw_disk_bus=virtio \
    --property hw_vif_model=virtio \
    --property testbed_source_digest="${IMAGE_DIGEST}" \
    -f value -c id
fi

for topology in "${REPOSITORY_ROOT}"/topology/staging.yaml "${REPOSITORY_ROOT}"/topology/exp.yaml; do
  declared="$(sed -n 's/^  edge_image: //p' "${topology}")"
  if [[ "${declared}" != "${IMAGE_NAME}" ]]; then
    echo "$(basename "${topology}") declares '${declared}'; set edge_image to '${IMAGE_NAME}'" >&2
    exit 1
  fi
done

echo "${IMAGE_NAME}"
