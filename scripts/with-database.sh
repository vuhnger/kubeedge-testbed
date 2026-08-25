#!/usr/bin/env bash
set -euo pipefail

REPOSITORY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENVIRONMENT="${TESTBED_ENVIRONMENT:?set TESTBED_ENVIRONMENT, for example staging}"
LOCAL_PORT="${TESTBED_DATABASE_PORT:-15432}"
NAMESPACE="${TESTBED_NAMESPACE:-testbed-system}"

cloud_address="$(cd "${REPOSITORY_ROOT}" && uv run python -c "
from pathlib import Path
from orchestrator.wiring import load_environment
environment = load_environment(Path.cwd(), '${ENVIRONMENT}')
print(environment.address_by_node[environment.cloud_node])
")"
[[ -n "${cloud_address}" ]] || { echo "no cloud node address for ${ENVIRONMENT}" >&2; exit 1; }

remote() {
  ssh -o BatchMode=yes -o ControlPath=none -o ConnectTimeout=10 "debian@${cloud_address}" "$@"
}

postgres_address="$(remote "sudo k3s kubectl -n ${NAMESPACE} get pod postgres-0 -o jsonpath={.status.podIP}")"
[[ -n "${postgres_address}" ]] || { echo "postgres-0 has no address yet" >&2; exit 1; }

password="$(remote "sudo k3s kubectl -n ${NAMESPACE} get secret postgres-credentials -o jsonpath={.data.password}" | base64 -d)"
[[ -n "${password}" ]] || { echo "postgres-credentials has no password" >&2; exit 1; }

ssh -o BatchMode=yes -o ControlPath=none -o ExitOnForwardFailure=yes \
  -f -N -L "${LOCAL_PORT}:${postgres_address}:5432" "debian@${cloud_address}"
tunnel="$(pgrep -f "L ${LOCAL_PORT}:${postgres_address}:5432" | head -1)"
trap '[[ -n "${tunnel}" ]] && kill "${tunnel}" 2>/dev/null || true' EXIT

TESTBED_DATABASE_PASSWORD="${password}" \
TESTBED_DATABASE_PORT="${LOCAL_PORT}" \
TESTBED_DATABASE_HOST=127.0.0.1 \
  "$@"
