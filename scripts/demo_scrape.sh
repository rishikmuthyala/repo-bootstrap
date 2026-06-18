#!/usr/bin/env bash
# Live demo of the Selenium browser layer:
#   plan → (scrape IBM Cloud, pausing for human login at blockers) → execute → verify → PDF
#
# Prerequisites for the browser layer:
#   * pip install selenium   (included in requirements.txt)
#   * Google Chrome + a matching chromedriver on PATH
# If Selenium/Chrome is unavailable, --scrape prints a warning and the rest of
# the pipeline still runs — so this script is safe to run anywhere.
#
# By default this runs CREDIT-FREE: it seeds the repo's setup-doc.json from the
# bundled fixture so the `workflow` command reuses it and never calls the
# Anthropic API (no credits required). Set FRESH=1 to instead generate a new
# plan via Claude (needs ANTHROPIC_API_KEY + credits).
#
# Env toggles:
#   FRESH=1        regenerate the plan via Claude (real API call; needs credits)
#   AUTO_YES=1     auto-confirm safe steps + generate local dev credentials
#   RESUME=1       skip steps already completed (execution-state.json)
#   HEADLESS=1     run the scraper browser headless (NOT recommended — you can't
#                  complete the login handoff without a visible window)
#   SCRAPE_URL=... extra URL for the scraper to visit (repeat by space-separating)
#
# Usage:
#   ./scripts/demo_scrape.sh [repo_path]                 # credit-free demo
#   FRESH=1 ./scripts/demo_scrape.sh                     # real LLM plan
#   SCRAPE_URL="https://cloud.ibm.com/iam/apikeys" ./scripts/demo_scrape.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="${1:-${ROOT}/test-repos/mcp-context-forge}"

cd "${ROOT}"
source "${ROOT}/.venv/bin/activate" 2>/dev/null || {
  python3 -m venv "${ROOT}/.venv"
  source "${ROOT}/.venv/bin/activate"
  pip install -r requirements.txt -q
}

# --demo-mode injects the fake IBM_INTERNAL_TOKEN credential step so the
# credential-pause flow demos reliably alongside the live browser handoff.
EXTRA=(--scrape --demo-mode)

if [[ "${FRESH:-}" == "1" ]]; then
  # Real LLM generation: force a fresh plan (requires credits).
  EXTRA+=(--regenerate)
  echo "FRESH=1 → will call the Anthropic API to generate a new setup plan."
else
  # Credit-free path: seed the cached plan from the fixture if it's missing, so
  # `workflow` reuses it and never touches the API.
  DOC="${REPO}/.repo-bootstrap/setup-doc.json"
  FIXTURE="${ROOT}/fixtures/trial-setup-doc.json"
  if [[ ! -f "${DOC}" ]]; then
    mkdir -p "$(dirname "${DOC}")"
    cp "${FIXTURE}" "${DOC}"
    echo "Seeded cached plan from fixture → ${DOC} (no API call)."
  else
    echo "Using existing cached plan → ${DOC} (no API call)."
  fi
fi

if [[ "${AUTO_YES:-}" == "1" ]]; then
  EXTRA+=(--yes)
fi
if [[ "${RESUME:-}" == "1" ]]; then
  EXTRA+=(--resume)
fi
if [[ "${HEADLESS:-}" == "1" ]]; then
  EXTRA+=(--scrape-headless)
fi
# Allow one or more extra scrape URLs via SCRAPE_URL (space-separated).
if [[ -n "${SCRAPE_URL:-}" ]]; then
  for url in ${SCRAPE_URL}; do
    EXTRA+=(--scrape-url "${url}")
  done
fi

echo "Running: python main.py workflow ${REPO} ${EXTRA[*]}"
python main.py workflow "${REPO}" "${EXTRA[@]}"
