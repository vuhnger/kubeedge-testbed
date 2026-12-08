#!/bin/sh
set -eu

[ "$#" -eq 1 ] || { echo "usage: router/metrics/build.sh <output file>" >&2; exit 2; }

repo="$(cd "$(dirname "$0")/../.." && pwd)"
output="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
version="$(yq '.telegraf' "${repo}/versions.yaml")"
source_dir="$(mktemp -d)"
trap 'rm -rf "${source_dir}"' EXIT

git -c advice.detachedHead=false clone --quiet --depth 1 --branch "${version}" \
	https://github.com/influxdata/telegraf.git "${source_dir}"
cd "${source_dir}"
export GOTOOLCHAIN=auto
env -u GOOS -u GOARCH go build -o tools/custom_builder/custom_builder ./tools/custom_builder
GOOS=linux GOARCH=amd64 LDFLAGS="-w -s" ./tools/custom_builder/custom_builder --quiet \
	--config "${repo}/router/metrics/telegraf.conf"
mv telegraf "${output}"
