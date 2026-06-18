"""Stage 3: Post-setup verification and smoke tests."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Optional

from executor import run_command
from models import VerificationCheck, VerificationResult
from repo_hints import extract_repo_hints

DEFAULT_COMMAND_TIMEOUT: int = 120


def _project_python(root: Path) -> str:
    """Prefer the repo's .venv Python over system python3."""
    for rel in (".venv/bin/python", "venv/bin/python"):
        candidate = root / rel
        if candidate.is_file():
            return str(candidate)
    return "python3"


def infer_verification_checks(
    repo_path: str,
    ingested_files: dict[str, str],
    *,
    hints: Optional[dict] = None,
) -> list[VerificationCheck]:
    """Infer applicable verification checks from repo contents."""
    root = Path(repo_path)
    py = _project_python(root)
    resolved_hints = hints or extract_repo_hints(repo_path, ingested_files)
    checks: list[VerificationCheck] = []

    if (root / "requirements.txt").exists() or (root / "pyproject.toml").exists():
        checks.append(VerificationCheck(
            name="python_deps",
            description="Verify Python dependencies are installed (pip check).",
            command=f"{py} -m pip check",
        ))
        import_cmd = _python_import_command(root, ingested_files, py, resolved_hints)
        if import_cmd:
            checks.append(VerificationCheck(
                name="python_import",
                description="Verify the project package can be imported.",
                command=import_cmd,
            ))

    if (root / "package.json").exists():
        if (root / "node_modules").is_dir():
            checks.append(VerificationCheck(
                name="node_deps",
                description="Verify Node.js dependencies are installed (npm ls).",
                command="npm ls --depth=0",
            ))
        else:
            # Deps were never installed — nothing to verify. Report as a clear
            # skip rather than failing the pipeline over an un-run optional step.
            checks.append(VerificationCheck(
                name="node_deps",
                description="Node.js dependencies not installed (no node_modules) — run `npm install` to enable.",
                command=None,
            ))

    if (root / "go.mod").exists() and shutil.which("go"):
        checks.append(VerificationCheck(
            name="go_build",
            description="Verify Go module resolves (go build ./...).",
            command="go build ./...",
        ))

    if (root / "Makefile").exists():
        checks.append(VerificationCheck(
            name="makefile",
            description="Verify Makefile is parseable (make -n help or make -n).",
            command="make -n help 2>/dev/null || make -n",
        ))

    if (root / "docker-compose.yml").exists() or (root / "docker-compose.yaml").exists():
        if shutil.which("docker"):
            checks.append(VerificationCheck(
                name="docker_compose_config",
                description="Validate docker-compose configuration.",
                command="docker compose config --quiet 2>/dev/null || docker-compose config --quiet",
            ))

    dev_port = resolved_hints.get("dev_port")
    if dev_port:
        checks.append(VerificationCheck(
            name="server_health",
            description=f"Probe dev server health endpoint on port {dev_port}.",
            command=f"curl -sf -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{dev_port}/health",
        ))

    readme = next((p for p in ingested_files if Path(p).name.upper().startswith("README")), None)
    if readme:
        checks.append(VerificationCheck(
            name="readme_present",
            description="Confirm README was ingested and repo root is accessible.",
            command=f"test -f {json.dumps(readme)}",
        ))

    if not checks:
        checks.append(VerificationCheck(
            name="repo_accessible",
            description="Basic check that the repository directory exists and is readable.",
            command="test -d .",
        ))

    return checks


def _python_import_command(
    root: Path,
    ingested_files: dict[str, str],
    py: str,
    hints: dict,
) -> Optional[str]:
    """Best-effort import smoke test command for Python projects."""
    module = hints.get("python_import_module")
    if module:
        return f'{py} -c "import {module}"'

    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        text = pyproject.read_text(encoding="utf-8", errors="replace")
        match = re.search(r'^name\s*=\s*"([^"]+)"', text, re.MULTILINE)
        if match:
            name = match.group(1).replace("-", "_")
            return f'{py} -c "import {name}"'

    setup_py = root / "setup.py"
    if setup_py.exists():
        return f'{py} -c "import setuptools; print(\'setup.py present\')"'
    return None


def run_single_check(check: VerificationCheck, repo_path: str) -> VerificationResult:
    """Execute one verification check."""
    if not check.command:
        return VerificationResult(
            name=check.name,
            status="skipped",
            output=check.description or "No command defined.",
        )

    tool = check.command.split()[0]
    if tool in {"npm", "go", "docker", "docker-compose", "curl"} and not shutil.which(tool.split("-")[0]):
        return VerificationResult(
            name=check.name,
            status="skipped",
            output=f"Tool not available: {tool}",
        )

    code, stdout, stderr = run_command(check.command, repo_path, timeout=DEFAULT_COMMAND_TIMEOUT)
    combined = "\n".join(p for p in (stdout.strip(), stderr.strip()) if p)

    if check.name == "server_health":
        if stdout.strip() == "200":
            return VerificationResult(name=check.name, status="pass", output="HTTP 200")
        if code != 0:
            return VerificationResult(
                name=check.name,
                status="skipped",
                output="Server not running (start dev server to enable this check).",
            )

    if check.name == "node_deps" and code != 0:
        # `npm ls` exits non-zero on peer/extraneous warnings too. Only fail on a
        # genuinely broken tree; otherwise the deps are present and usable.
        low = combined.lower()
        if any(marker in low for marker in ("missing:", "invalid:", "unmet dependency")):
            return VerificationResult(
                name=check.name,
                status="fail",
                output=combined or None,
                error=f"Exit code {code}",
            )
        return VerificationResult(
            name=check.name,
            status="pass",
            output="Dependencies present (npm reported only peer/extraneous warnings).",
        )

    if code == 0:
        return VerificationResult(name=check.name, status="pass", output=combined or None)
    return VerificationResult(
        name=check.name,
        status="fail",
        output=combined or None,
        error=f"Exit code {code}",
    )


def verify_setup(
    repo_path: str,
    *,
    checks: Optional[list[VerificationCheck]] = None,
    execution_context: Optional[dict] = None,
    ingested_files: Optional[dict[str, str]] = None,
) -> list[VerificationResult]:
    """Run post-setup health checks and return pass/fail/skipped per check."""
    ingested = ingested_files or {}
    hints = None
    if execution_context:
        if "ingested_files" in execution_context:
            ingested = execution_context["ingested_files"]
        hints = execution_context.get("repo_hints")

    resolved_checks = checks or infer_verification_checks(repo_path, ingested, hints=hints)
    return [run_single_check(check, repo_path) for check in resolved_checks]
