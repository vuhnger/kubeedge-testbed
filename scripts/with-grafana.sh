#!/usr/bin/env bash
set -euo pipefail

REPOSITORY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENVIRONMENT="${TESTBED_ENVIRONMENT:?set TESTBED_ENVIRONMENT, for example exp}"
LOCAL_PORT="${TESTBED_GRAFANA_PORT:-13000}"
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

grafana_address="$(remote "sudo k3s kubectl -n ${NAMESPACE} get pod -l app.kubernetes.io/name=grafana -o jsonpath={.items[0].status.podIP}")"
[[ -n "${grafana_address}" ]] || { echo "grafana has no address yet" >&2; exit 1; }

password="$(remote "sudo k3s kubectl -n ${NAMESPACE} get secret grafana-credentials -o jsonpath={.data.admin-password}" | base64 -d)"
[[ -n "${password}" ]] || { echo "grafana-credentials has no admin-password" >&2; exit 1; }

if command -v pbcopy > /dev/null; then
  printf %s "${password}" | pbcopy
  echo "http://127.0.0.1:${LOCAL_PORT} as admin, password is on the clipboard"
else
  echo "http://127.0.0.1:${LOCAL_PORT} as admin, fetch the password with:"
  echo "  ssh debian@${cloud_address} sudo k3s kubectl -n ${NAMESPACE} get secret grafana-credentials -o jsonpath={.data.admin-password} | base64 -d"
fi

exec ssh -o BatchMode=yes -o ControlPath=none -o ExitOnForwardFailure=yes \
  -N -L "${LOCAL_PORT}:${grafana_address}:3000" "debian@${cloud_address}"
