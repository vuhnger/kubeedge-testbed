REPOSITORY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAMESPACE="${TESTBED_NAMESPACE:-testbed-system}"

cloud_address="$(cd "${REPOSITORY_ROOT}" && uv run python -c "
from pathlib import Path
from orchestrator.remote import load_environment
environment = load_environment(Path.cwd(), '${ENVIRONMENT:?}')
print(environment.address_by_node[environment.cloud_node])
")"
[[ -n "${cloud_address}" ]] || { echo "no cloud node address for ${ENVIRONMENT}" >&2; exit 1; }

remote() {
  ssh -o BatchMode=yes -o ControlPath=none -o ConnectTimeout=10 "debian@${cloud_address}" "$@"
}
