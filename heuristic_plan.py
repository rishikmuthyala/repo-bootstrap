"""Local, no-API repo analysis and setup-plan generation.

Used by the guided mode as a fallback when the Anthropic API is unavailable (no
key or no credits). It reads the same ingested files the LLM would and applies
deterministic rules to produce:

  * analyze_repo()          -> a human-narratable summary (name, stack, important
                               files, aggregated requirements, credentials needed)
  * build_heuristic_document() -> a SetupDocument with categorized SetupSteps

The output schema is identical to the LLM path, so the rest of the pipeline
(executor, verify, guide export) doesn't care which source produced the plan.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from models import SetupDocument, SetupStep, StepCategory
from repo_hints import extract_repo_hints

# Env keys that look like secrets and should become requires_credential steps.
_SECRET_KEY_RE = re.compile(r"(SECRET|TOKEN|PASSWORD|PASSWD|API[_-]?KEY|ACCESS[_-]?KEY|PRIVATE[_-]?KEY|CLIENT_SECRET)", re.I)
# Keys we can safely auto-generate locally rather than asking the human.
_AUTO_GENERATED_KEYS = {"JWT_SECRET_KEY", "AUTH_ENCRYPTION_SECRET"}

# Known IBM / external credential hints: name fragment -> (where, how).
_CREDENTIAL_GUIDES: dict[str, str] = {
    "WATSONX": "IBM Cloud watsonx.ai → API keys (https://cloud.ibm.com/iam/apikeys). Create a key scoped to your watsonx project, then paste it here.",
    "IBM_CLOUD": "IBM Cloud → Manage → Access (IAM) → API keys (https://cloud.ibm.com/iam/apikeys). Create an API key and paste it here.",
    "IBM_INTERNAL": "Request from your team's internal credentials vault / IBM w3 access portal. Paste the issued token here.",
    "OPENAI": "OpenAI dashboard → API keys (https://platform.openai.com/api-keys). Create a secret key and paste it here.",
    "GITHUB": "GitHub → Settings → Developer settings → Personal access tokens. Create a token with the scopes the repo needs.",
}


def _detect_languages(repo_path: str, ingested_files: dict[str, str]) -> list[str]:
    root = Path(repo_path)
    langs: list[str] = []
    if (root / "pyproject.toml").exists() or (root / "requirements.txt").exists() or any(
        p.endswith("requirements.txt") for p in ingested_files
    ):
        langs.append("Python")
    if (root / "package.json").exists():
        langs.append("Node.js")
    if (root / "go.mod").exists():
        langs.append("Go")
    if (root / "Cargo.toml").exists():
        langs.append("Rust")
    if (root / "pom.xml").exists() or any(p.startswith("build.gradle") for p in ingested_files):
        langs.append("Java")
    return langs or ["Unknown"]


def _important_files(ingested_files: dict[str, str]) -> list[str]:
    """The handful of files that most define how to set the repo up."""
    priority = [
        "README.md", "README.rst", "CONTRIBUTING.md", "DEVELOPING.md",
        "pyproject.toml", "requirements.txt", "package.json", "go.mod",
        "Cargo.toml", "pom.xml", "Makefile", "justfile",
        ".env.example", ".env.sample",
        "docker-compose.yml", "docker-compose.yaml", "Dockerfile",
    ]
    found = [p for p in priority if p in ingested_files]
    # Add the first CI workflow if present, for completeness.
    ci = sorted(p for p in ingested_files if p.startswith(".github/workflows/"))
    if ci:
        found.append(ci[0])
    return found


def _env_secret_keys(ingested_files: dict[str, str]) -> list[str]:
    env_text = ingested_files.get(".env.example") or ingested_files.get(".env.sample") or ""
    keys: list[str] = []
    for line in env_text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0].strip()
        if _SECRET_KEY_RE.search(key) and key not in _AUTO_GENERATED_KEYS:
            keys.append(key)
    # De-dup, preserve order.
    seen: set[str] = set()
    return [k for k in keys if not (k in seen or seen.add(k))]


def _credential_instructions(key: str) -> str:
    upper = key.upper()
    for fragment, guide in _CREDENTIAL_GUIDES.items():
        if fragment in upper:
            return guide
    return (
        f"Obtain a value for {key} from the service it belongs to (check the repo's "
        "README / .env.example for the provider). Paste it here when ready."
    )


def analyze_repo(repo_path: str, ingested_files: dict[str, str]) -> dict[str, Any]:
    """Produce a narratable summary of the repo's setup landscape (no API)."""
    root = Path(repo_path)
    hints = extract_repo_hints(repo_path, ingested_files)
    languages = _detect_languages(repo_path, ingested_files)
    important = _important_files(ingested_files)
    secret_keys = _env_secret_keys(ingested_files)

    requirements: list[str] = []
    if "Python" in languages:
        requirements.append("A Python 3.11+ virtual environment with project dependencies installed")
    if "Node.js" in languages:
        requirements.append("Node.js dependencies installed via npm")
    if "Go" in languages:
        requirements.append("Go toolchain to build the module")
    if (root / ".env.example").exists() or ".env.example" in ingested_files:
        requirements.append("A local .env file copied from .env.example")
    if hints.get("makefile_targets"):
        requirements.append("Make available to run the project's Makefile targets")
    has_compose = any(
        p in ingested_files for p in ("docker-compose.yml", "docker-compose.yaml")
    ) or (root / "docker-compose.yml").exists()
    if has_compose:
        requirements.append("Docker / Docker Compose to launch backing services")
    if secret_keys:
        requirements.append(
            "Credentials for: " + ", ".join(secret_keys)
        )

    return {
        "repo_name": root.resolve().name,
        "repo_path": str(root.resolve()),
        "languages": languages,
        "important_files": important,
        "file_count": len(ingested_files),
        "requirements": requirements,
        "credentials": secret_keys,
        "dev_port": hints.get("dev_port"),
        "makefile_targets": hints.get("makefile_targets", []),
        "has_compose": has_compose,
    }


def build_heuristic_document(
    repo_path: str,
    ingested_files: dict[str, str],
    *,
    analysis: Optional[dict[str, Any]] = None,
) -> SetupDocument:
    """Construct a categorized SetupDocument from repo contents, no API call."""
    info = analysis or analyze_repo(repo_path, ingested_files)
    root = Path(repo_path)
    hints = extract_repo_hints(repo_path, ingested_files)
    targets = set(hints.get("makefile_targets", []))
    steps: list[SetupStep] = []

    def add(title, description, category, command=None, cred=None, cred_help=None):
        steps.append(SetupStep(
            step_number=len(steps) + 1,
            title=title,
            description=description,
            category=category,
            command=command,
            credential_name=cred,
            credential_instructions=cred_help,
        ))

    # --- Language toolchain checks + installs ---
    if "Python" in info["languages"]:
        add(
            "Verify Python version",
            "Confirm Python 3.11+ is available before creating the environment.",
            StepCategory.SAFE_AUTOMATE,
            command="python3 --version",
        )
        install_cmd = "python3 -m venv .venv && . .venv/bin/activate && pip install -e ."
        if (root / "requirements.txt").exists() or "requirements.txt" in ingested_files:
            install_cmd = "python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt"
        if "install-dev" in targets:
            install_cmd = "make install-dev"
        elif "install" in targets:
            install_cmd = "make install"
        add(
            "Create virtual environment and install dependencies",
            "Create an isolated .venv and install the project's Python dependencies.",
            StepCategory.SAFE_AUTOMATE,
            command=install_cmd,
        )

    if "Node.js" in info["languages"]:
        add(
            "Install Node.js dependencies",
            "Install frontend/web dependencies declared in package.json.",
            StepCategory.SAFE_AUTOMATE,
            command="npm install",
        )

    if "Go" in info["languages"]:
        add(
            "Build Go module",
            "Resolve and build the Go module to confirm the toolchain works.",
            StepCategory.SAFE_AUTOMATE,
            command="go build ./...",
        )

    # --- Environment file (overwrites local config -> needs confirmation) ---
    if (root / ".env.example").exists() or ".env.example" in ingested_files:
        add(
            "Copy environment configuration",
            "Copy .env.example to .env. This can overwrite an existing .env, so confirm first.",
            StepCategory.NEEDS_CONFIRMATION,
            command="cp -n .env.example .env || true",
        )

    # --- Locally generated secrets (safe, no human needed) ---
    env_text = ingested_files.get(".env.example", "")
    if any(k in env_text for k in _AUTO_GENERATED_KEYS):
        cmd = None
        if (root / "mcpgateway").is_dir():
            cmd = "python3 -m mcpgateway.scripts.init_secrets --stdout"
        if cmd:
            add(
                "Generate local JWT / encryption secrets",
                "Generate the locally-required secrets referenced in .env.example.",
                StepCategory.SAFE_AUTOMATE,
                command=cmd,
            )

    # --- Credentials the human must obtain (pause + how-to) ---
    for key in info["credentials"]:
        add(
            f"Provide {key}",
            f"This repo needs a {key}. You'll be prompted to paste it (input is hidden).",
            StepCategory.REQUIRES_CREDENTIAL,
            cred=key,
            cred_help=_credential_instructions(key),
        )

    # --- Start services (side effects -> needs confirmation) ---
    if info["has_compose"]:
        add(
            "Start backing services via Docker Compose",
            "Launch databases/services with docker compose. Requires Docker running and binds local ports.",
            StepCategory.NEEDS_CONFIRMATION,
            command="docker compose up -d",
        )
    elif "dev" in targets or "run" in targets:
        target = "dev" if "dev" in targets else "run"
        add(
            f"Start the development server (make {target})",
            "Launch the app's development server to confirm it boots.",
            StepCategory.NEEDS_CONFIRMATION,
            command=f"make {target}",
        )

    if not steps:
        add(
            "Review the repository README",
            "No standard setup tooling was detected automatically; open the README and follow its instructions.",
            StepCategory.NEEDS_CONFIRMATION,
            command=None,
        )

    return SetupDocument(
        repo_path=str(root.resolve()),
        steps=steps,
        metadata={
            "model": "heuristic-local",
            "source": "heuristic_plan",
            "languages": info["languages"],
            "ingested_file_count": info["file_count"],
            "repo_hints": hints,
        },
    )
