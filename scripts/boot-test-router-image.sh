#!/usr/bin/env bash
set -euo pipefail

IMAGE_ARCHIVE="${1:?usage: boot-test-router-image.sh path/to/openwrt-router.img.gz}"
SCRIPT_DIRECTORY="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

tar -c \
  -C "$(dirname "${IMAGE_ARCHIVE}")" "$(basename "${IMAGE_ARCHIVE}")" \
  -C "${SCRIPT_DIRECTORY}" boot_test_router_image.py \
  | docker run -i --rm debian:12-slim sh -c '
      set -e
      mkdir /test
      tar -x -C /test
      apt-get update -qq >/dev/null
      DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
        qemu-system-x86 openssh-client python3 >/dev/null 2>&1
      gunzip -c /test/*.img.gz > /test/router.img
      python3 -I /test/boot_test_router_image.py /test/router.img
    '
