"""Automate instruction-only steps (URLs, health probes) from setup documents."""

from __future__ import annotations

import re
from typing import Any, Optional

from models import SetupStep

_LOCAL_URL = re.compile(r"https?://(?:localhost|127\.0\.0\.1)[^\s'\"<>)]*", re.I)


def infer_automation_command(step: SetupStep, repo_hints: Optional[dict[str, Any]] = None) -> Optional[str]:
    """Convert a human instruction step into a safe local automation command if possible.

    Only automates local probes (curl health/admin URLs). Never fetches external sites.
    """
    hints = repo_hints or {}
    if step.command:
        return step.command

    text = " ".join(
        filter(None, [step.title, step.description, step.credential_instructions or ""])
    )

    local_urls = _LOCAL_URL.findall(text)
    if local_urls:
        url = local_urls[0].rstrip(".,;)")
        return f"curl -sf -o /dev/null -w 'HTTP %{{http_code}}' {url}"

    dev_port = hints.get("dev_port")
    title_lower = step.title.lower()
    desc_lower = step.description.lower()

    if dev_port and ("admin ui" in title_lower or "admin ui" in desc_lower):
        return f"curl -sf -o /dev/null -w 'HTTP %{{http_code}}' http://127.0.0.1:{dev_port}/admin"

    if dev_port and ("health" in title_lower or "health" in desc_lower):
        return f"curl -sf -o /dev/null -w 'HTTP %{{http_code}}' http://127.0.0.1:{dev_port}/health"

    if dev_port and ("server starts" in title_lower or "development server" in desc_lower):
        return None  # long-running — handled by make dev with timeout in executor

    return None


def automation_note(step: SetupStep, command: str) -> str:
    """Explain when we inferred a command from instructions."""
    if step.command:
        return ""
    return f"[auto] Ran inferred check from instructions: {command}"
