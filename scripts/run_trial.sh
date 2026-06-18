#!/usr/bin/env bash
# End-to-end trial against the bundled IBM test repository.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="${ROOT}/test-repos/mcp-context-forge"
VENV="${ROOT}/.venv"

cd "${ROOT}"

if [[ ! -d "${REPO}" ]]; then
  echo "Cloning IBM/mcp-context-forge into test-repos/ ..."
  mkdir -p test-repos
  git clone --depth 1 https://github.com/IBM/mcp-context-forge.git "${REPO}"
fi

if [[ ! -d "${VENV}" ]]; then
  python3 -m venv "${VENV}"
  source "${VENV}/bin/activate"
  pip install -r requirements.txt
else
  source "${VENV}/bin/activate"
fi

if [[ ! -f "${ROOT}/.env" ]]; then
  echo ""
  echo "No .env found — using offline fixture for Stage 1."
  echo "For real LLM document generation: cp .env.example .env && set ANTHROPIC_API_KEY"
  echo ""
  python main.py setup "${REPO}" --use-cached-doc --output fixtures/trial-setup-doc.json --dry-run --demo-mode
  exit $?
fi

echo "=== Stage 0–1: ingest + generate (demo credential step) ==="
python main.py setup "${REPO}" --generate-only --demo-mode

echo ""
echo "=== Stages 0–3: full pipeline dry-run (no commands executed) ==="
python main.py setup "${REPO}" --use-cached-doc --dry-run --demo-mode
