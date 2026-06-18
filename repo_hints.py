"""Extract Makefile targets, ports, and other ground-truth hints from ingested files."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any


def extract_repo_hints(repo_path: str, ingested_files: dict[str, str]) -> dict[str, Any]:
    """Build a hints dict from ingested repo files for doc generation and refinement."""
    root = Path(repo_path)
    hints: dict[str, Any] = {}

    makefile = ingested_files.get("Makefile") or ingested_files.get("makefile") or ""
    if makefile:
        hints["makefile_targets"] = _extract_makefile_targets(makefile)
        dev_port = _extract_dev_port_from_makefile(makefile)
        if dev_port:
            hints["dev_port"] = dev_port

    env_text = ingested_files.get(".env.example") or ingested_files.get(".env.sample") or ""
    if env_text:
        for key in ("PORT", "HOST", "DATABASE_URL"):
            match = re.search(rf"^{key}=(.+)$", env_text, re.MULTILINE)
            if match:
                hints[key.lower()] = match.group(1).strip()

    if "dev_port" not in hints and hints.get("port"):
        try:
            hints["dev_port"] = int(str(hints["port"]).split()[0])
        except ValueError:
            pass

    if (root / "mcpgateway").is_dir():
        hints["python_import_module"] = "mcpgateway"
    elif (root / ".venv").is_dir():
        hints["has_project_venv"] = True

    migrate_aliases = _migration_target_aliases(hints.get("makefile_targets", []))
    if migrate_aliases:
        hints["migration_commands"] = migrate_aliases

    return hints


def _extract_makefile_targets(makefile: str) -> list[str]:
    targets: list[str] = []
    for line in makefile.splitlines():
        if line.startswith((".PHONY", "\t", "#", " ", "$")):
            continue
        match = re.match(r"^([a-zA-Z0-9_.-]+):", line)
        if match:
            targets.append(match.group(1))
    return sorted(set(targets))


def _extract_dev_port_from_makefile(makefile: str) -> int | None:
    patterns = [
        r"--port\s+(\d+)",
        r":(\d{4,5})\s",
        r"localhost:(\d+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, makefile)
        if match:
            return int(match.group(1))
    return None


def _migration_target_aliases(targets: list[str]) -> list[str]:
    aliases: list[str] = []
    for name in ("db-upgrade", "migrate", "db-migrate", "alembic-upgrade"):
        if name in targets:
            aliases.append(f"make {name}")
    return aliases


def hints_summary_for_prompt(hints: dict[str, Any]) -> str:
    """Format hints as a short block appended to the LLM user message."""
    lines = ["Repository ground-truth hints (prefer these over README guesses):"]
    if hints.get("makefile_targets"):
        sample = ", ".join(hints["makefile_targets"][:40])
        extra = len(hints["makefile_targets"]) - 40
        if extra > 0:
            sample += f", ... (+{extra} more)"
        lines.append(f"- Makefile targets: {sample}")
    if hints.get("migration_commands"):
        lines.append(f"- Database migration commands: {', '.join(hints['migration_commands'])}")
    if hints.get("dev_port"):
        lines.append(f"- Dev server port (from Makefile/.env): {hints['dev_port']}")
    if hints.get("host"):
        lines.append(f"- Host binding: {hints['host']}")
    if hints.get("python_import_module"):
        lines.append(f"- Primary Python import module: {hints['python_import_module']}")
    lines.append("- Use exact Makefile target names in commands (e.g. db-upgrade not migrate if only db-upgrade exists).")
    return "\n".join(lines)


def refine_steps_with_hints(steps: list, hints: dict[str, Any]) -> list:
    """Post-process generated steps to fix common Makefile/port inaccuracies."""
    targets = set(hints.get("makefile_targets", []))
    dev_port = hints.get("dev_port")

    for step in steps:
        if step.command and "make migrate" in step.command:
            if "migrate" not in targets and "db-upgrade" in targets:
                step.command = step.command.replace("make migrate", "make db-upgrade")

        text = " ".join(
            filter(None, [step.title, step.description, step.command, step.credential_instructions])
        )
        if dev_port and "4444" in text:
            step.description = step.description.replace("4444", str(dev_port))
            step.title = step.title.replace("4444", str(dev_port))
            if step.credential_instructions:
                step.credential_instructions = step.credential_instructions.replace("4444", str(dev_port))
        if dev_port and "localhost:" in step.description:
            step.description = re.sub(
                r"http://localhost:\d+",
                f"http://localhost:{dev_port}",
                step.description,
            )
        if dev_port and step.credential_instructions and "localhost:" in step.credential_instructions:
            step.credential_instructions = re.sub(
                r"http://localhost:\d+",
                f"http://localhost:{dev_port}",
                step.credential_instructions,
            )

    return steps
