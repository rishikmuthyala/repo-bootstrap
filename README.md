# repo-bootstrap

Automated tool for the IBM Integration track hackathon: read a software repository, generate an ordered local-setup guide, execute it safely with human-in-the-loop for risky steps, and verify the result.

## Core design principle

Every generated setup step belongs to **exactly one** category:

| Category | Behavior |
|----------|----------|
| `safe_automate` | Non-destructive, reversible actions (installs, clones, scaffolding). Run automatically — no confirmation. |
| `needs_confirmation` | Side effects: overwrites config, global installs, ambiguous choices. Show the exact command; require explicit **y/n** before running. |
| `requires_credential` | API keys, tokens, SSO, VPN, internal IBM access. Pause, explain what to obtain and from where, collect via **masked input** (never echo or log raw values). |

**Never** auto-run `needs_confirmation` or `requires_credential` steps. **Never** print or log raw credential values (terminal, files, or logs).

## Architecture

Four pipeline stages plus a CLI orchestrator:

```
┌─────────────┐    ┌──────────────┐    ┌───────────┐    ┌─────────┐
│  Stage 0    │───▶│   Stage 1    │───▶│  Stage 2  │───▶│ Stage 3 │
│  ingest.py  │    │generate_doc.py│    │executor.py│    │verify.py│
└─────────────┘    └──────────────┘    └───────────┘    └─────────┘
       ▲                  ▲                  ▲                ▲
       └──────────────────┴──────────────────┴────────────────┘
                              main.py
```

### Stage 0 — `ingest.py`

Reads a local repo directory and extracts text from setup-relevant files into `{filepath: content}`:

- README, CONTRIBUTING, `.env.example`
- Manifests: `package.json`, `requirements.txt`, `pom.xml`, `pyproject.toml`, etc.
- Docker: `Dockerfile`, `docker-compose*.yml`
- CI: `.github/workflows/*`, `.gitlab-ci.yml`, `Jenkinsfile`
- Build: `Makefile`, `docs/**`

### Stage 1 — `generate_doc.py`

Sends ingested content to the Anthropic API (`claude-sonnet-4-6`) with a system prompt that returns a **JSON array** of setup steps:

- Fields: `step_number`, `title`, `description`, `category`, `command`, `credential_name`, `credential_instructions`
- Reconciles conflicts across files (e.g. Node version mismatch) as `needs_confirmation` steps
- JSON-only output, validated parsing, one retry on parse failure
- `--demo-mode` (via `main.py`) injects a fake `IBM_INTERNAL_TOKEN` `requires_credential` step for live demos

### Stage 2 — `executor.py`

Walks steps in order, branching on `category`:

- `safe_automate` → `subprocess`
- `needs_confirmation` → show command, `y/n` prompt
- `requires_credential` → instructions + `getpass` (masked), set env for later steps

Tracks `StepResult` per step (status, output, error). Credentials are never logged.

### Stage 3 — `verify.py`

Post-setup health checks:

- Dependency installation verified
- Services boot without immediate crash
- Basic smoke tests from repo docs/CI

Returns `pass` / `fail` / `skipped` per check.

### Orchestrator — `main.py`

CLI entry point using **rich** for panels, tables, and colored status:

```bash
python main.py setup /path/to/repo
python main.py setup /path/to/repo --demo-mode
python main.py setup /path/to/repo --dry-run
```

## Project layout

```
repo-bootstrap/
├── main.py              # CLI orchestrator (Stages 0–3)
├── ingest.py            # Stage 0: file ingestion
├── generate_doc.py      # Stage 1: LLM setup document generation
├── executor.py          # Stage 2: category-aware execution
├── verify.py            # Stage 3: smoke tests & health checks
├── models.py            # Shared dataclasses (SetupStep, StepResult, etc.)
├── export_markdown.py     # Markdown SETUP.md export
├── repo_hints.py          # Makefile/port hints + doc refinement
├── execution_state.py     # --resume checkpointing
├── browser_session.py     # Selenium driver w/ persistent Chrome profile
├── layout_signatures.py   # DOM signatures: IBM Cloud vs login/SSO blockers
├── scraper.py             # Two-state scraper (reuse-session / blocked)
├── scrape_integration.py  # Merge scraped docs into ingest; access context
├── scripts/
│   ├── demo.sh            # Hackathon demo script
│   ├── demo_scrape.sh     # Demo: browser layer (--scrape --demo-mode)
│   └── run_trial.sh
```

## Guided mode — `guide` (conversational, current repo)

The friendliest entry point. Run it from inside any repo and it talks you through
setup:

```bash
# Easiest: the ./guide launcher (handles the venv for you)
./guide                  # set up the directory you run it from
./guide /path/to/repo    # set up another repo
./guide --auto           # run it autonomously, no prompt
./guide --manual         # just write the guide

# Equivalent, via Python directly
python main.py guide        # defaults to current dir
python main.py guide . --auto
python main.py guide . --manual
```

Tip: symlink `guide` onto your PATH (e.g. `ln -s "$PWD/guide" /usr/local/bin/guide`)
and then just run `guide` from inside any project.

What it does:

1. **Reads your repo and explains it** — where you are, the detected stack, the
   files that define setup, and the aggregated requirements (incl. which
   credentials you'll need and why).
2. **Writes a setup guide** (`.repo-bootstrap/setup-guide.pdf` / `.html` /
   `SETUP.md`). Plan source is Claude when an API key is available, otherwise a
   **built-in local analyzer** so it works with no API credits.
3. **Asks how to proceed** — read the guide and do it yourself, or let the agent
   run it.
4. **Autonomous run:** safe steps execute automatically; side-effecting steps
   pause for a yes/no; credential steps stop, tell you exactly where to get the
   value (e.g. IBM Cloud watsonx API keys), and take it via masked input. If a
   step fails it shows the error and offers to let you fix it and retry.
5. **Finishes** with a final verification pass and a clear "you're all set"
   message.

No Anthropic credits required — the local analyzer covers Python/Node/Go/Java
repos, `.env.example` credential detection, Makefile targets, and Docker Compose.

## Browser layer — `workflow --scrape` (Selenium)

An optional browser-automation layer for setup steps that live behind IBM Cloud /
internal SSO. It runs **before** Stage 1 so anything it captures feeds the plan.

It is a **two-state machine** built around a *persistent* Chrome profile
(`<repo>/.repo-bootstrap/browser-profile/`, git-ignored), so a session you sign
into once is reused on later runs:

| State | Meaning | Behavior |
|-------|---------|----------|
| `REUSE_SESSION` | A valid session is in effect and a known authenticated layout (IBM Cloud, Carbon apps) is on screen | `reuse_credentials_sequence` scrapes the page and keeps going |
| `BLOCKED` | A login / SSO / MFA / VPN wall is detected | `bypass_sequence` parks the scraper, **hands the live browser to you** to authenticate, polls until the wall clears, then `return_to_workflow` flips back to `REUSE_SESSION` |

`detect_layout` checks **blocker signatures before authenticated ones** — when in
doubt it hands off to the human rather than barreling through.

**Safety:** the "bypass" is a human handoff, not an attempt to defeat an auth
control. This layer never types, reads, or logs a credential value — it captures
only visible page text, and `access`-kind pages (IAM/credential screens) are
recorded as the *location* of a secret, never the secret itself. Scraped docs are
merged into the Stage 0 ingest set; credential-source pages are attached to the
plan as `scraped_access_context` metadata.

```bash
# Reuse a persistent IBM Cloud session; pause for login at blockers
python main.py workflow test-repos/mcp-context-forge --scrape --demo-mode

# Add extra pages for the scraper to visit
python main.py workflow test-repos/mcp-context-forge --scrape \
  --scrape-url https://cloud.ibm.com/iam/apikeys

# Or use the demo script (adds --demo-mode for the credential-pause flow)
./scripts/demo_scrape.sh
AUTO_YES=1 SCRAPE_URL="https://cloud.ibm.com/iam/apikeys" ./scripts/demo_scrape.sh
```

Requires `pip install selenium` plus Google Chrome and a matching chromedriver.
If Selenium or Chrome is unavailable, `--scrape` prints a warning and the rest of
the pipeline runs normally.

## Setup (developers)

```bash
cd repo-bootstrap
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # add ANTHROPIC_API_KEY for Stage 1
```

## Status

Stages 0–3 are implemented. Use the bundled IBM test repo to validate the pipeline.

## Automated workflow (recommended)

One command runs **everything**: read repo → generate plan → **execute instructions** → verify → export PDF.

```bash
# Interactive — pauses at credentials (best for live demo)
python main.py workflow test-repos/mcp-context-forge --demo-mode

# Fully automated dev setup (auto secrets, auto local URL checks)
python main.py workflow test-repos/mcp-context-forge --demo-mode --yes

# Resume after interrupt
python main.py workflow test-repos/mcp-context-forge --yes --resume

# Or use the script
./scripts/demo.sh
```

**What gets automated from the instructions:**
- All `safe_automate` commands (`cp .env`, `make install-dev`, etc.)
- Local URL checks from the guide (`curl http://localhost:8000/admin`) even when the step has no shell command
- Credentials & destructive steps **pause for you** (unless `--yes` with generated dev secrets)

**What is NOT automated:** external websites (OpenAI console, IBM Cloud portal) — those stay as human instructions in the PDF.

## Trial run (IBM repo)

A shallow clone of **[IBM/mcp-context-forge](https://github.com/IBM/mcp-context-forge)** lives in `test-repos/mcp-context-forge`.

```bash
# Full hackathon demo (generate + execute; pauses at credentials)
chmod +x scripts/demo.sh
./scripts/demo.sh

# Non-interactive / resume interrupted runs
AUTO_YES=1 ./scripts/demo.sh
RESUME=1 AUTO_YES=1 ./scripts/demo.sh
```

### CLI flags

| Flag | Purpose |
|------|---------|
| `--generate-only` | Stages 0–1 only; write JSON (+ `--markdown` for SETUP.md) |
| `--use-cached-doc` | Skip LLM call; load existing setup-doc.json |
| `--dry-run` | Show execution plan without running commands |
| `--yes` / `-y` | Auto-confirm and generate local dev credentials |
| `--resume` | Skip steps already completed (see execution-state.json) |
| `--guide` | Export intern-friendly **HTML + PDF** (`setup-guide.html` / `setup-guide.pdf`) |
| `--markdown` | Export developer Markdown `SETUP.md` |
| `--demo-mode` | Inject fake IBM_INTERNAL_TOKEN credential step |

### Outputs

```
<repo>/.repo-bootstrap/setup-guide.pdf    # downloadable PDF for interns (--guide)
<repo>/.repo-bootstrap/setup-guide.html   # styled browser view (--guide)
<repo>/.repo-bootstrap/setup-doc.json     # machine-readable plan
<repo>/.repo-bootstrap/SETUP.md           # developer markdown (--markdown)
<repo>/.repo-bootstrap/execution-state.json  # resume checkpoint (--resume)
```

Manual steps:

```bash
# Stage 0 only — ingest (537 setup-relevant files discovered)
python main.py setup test-repos/mcp-context-forge --generate-only
# ^ stops after Stage 1 if ANTHROPIC_API_KEY is set in .env

# Full pipeline dry-run using offline fixture (no API key needed)
python main.py setup test-repos/mcp-context-forge \
  --use-cached-doc --output fixtures/trial-setup-doc.json --dry-run

# Real LLM document generation + save JSON
cp .env.example .env   # add ANTHROPIC_API_KEY
python main.py setup test-repos/mcp-context-forge --generate-only --demo-mode
# → writes test-repos/mcp-context-forge/.repo-bootstrap/setup-doc.json
```

Generated setup documents are saved to `<repo>/.repo-bootstrap/setup-doc.json` (or `--output` path).

## Tech stack

- Python 3.10+
- [anthropic](https://github.com/anthropics/anthropic-sdk-python) — Stage 1
- [rich](https://github.com/Textualize/rich) — terminal UI
- [python-dotenv](https://github.com/theskumar/python-dotenv) — env loading
- `getpass`, `subprocess`, `argparse` — Stage 2 CLI execution
