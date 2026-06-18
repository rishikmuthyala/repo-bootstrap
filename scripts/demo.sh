#!/usr/bin/env bash
# Full automated workflow: plan → execute instructions → verify → PDF
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="${1:-${ROOT}/test-repos/mcp-context-forge}"

cd "${ROOT}"
source "${ROOT}/.venv/bin/activate" 2>/dev/null || {
  python3 -m venv "${ROOT}/.venv"
  source "${ROOT}/.venv/bin/activate"
  pip install -r requirements.txt -q
}

EXTRA=(--demo-mode)
if [[ "${AUTO_YES:-}" == "1" ]]; then
  EXTRA+=(--yes)
fi
if [[ "${RESUME:-}" == "1" ]]; then
  EXTRA+=(--resume)
fi

python main.py workflow "${REPO}" "${EXTRA[@]}"
