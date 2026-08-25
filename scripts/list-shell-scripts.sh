#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

git ls-files -z | while IFS= read -r -d '' path; do
  [ -f "${path}" ] || continue
  case "$(head -c 128 "${path}" | head -1)" in
    '#!'*sh | '#!'*sh\ *) printf '%s\n' "${path}" ;;
  esac
done
