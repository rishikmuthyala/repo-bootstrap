"""Stage 1: Generate a structured setup document via the Anthropic API."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Optional

import anthropic

import ingest
from models import SetupDocument, SetupStep, StepCategory
from repo_hints import extract_repo_hints, hints_summary_for_prompt, refine_steps_with_hints

SYSTEM_PROMPT: str = """
You are a repository setup analyst. Given contents of setup-relevant files from a
software repository, produce a detailed, ordered, step-by-step setup plan as a
JSON array. Each step must have exactly these fields:
  - step_number (int, 1-based, sequential)
  - title (str)
  - description (str)
  - category (str): one of "safe_automate", "needs_confirmation", "requires_credential"
  - command (str or null): shell command to run, if applicable
  - credential_name (str or null): env var or secret name, if category is requires_credential
  - credential_instructions (str or null): where/how the human obtains the credential

Category rules (strict):
  - safe_automate: non-destructive, reversible installs/scaffolding — auto-run OK
  - needs_confirmation: overwrites config, global installs, side effects — human y/n first
  - requires_credential: API keys, tokens, SSO, VPN, internal access — pause for masked input

Reconcile conflicts across files (e.g. different Node versions in README vs CI) by
creating needs_confirmation steps that flag the conflict and propose a resolution.

When repository ground-truth hints are provided (Makefile targets, ports, migration
commands), use those exact values in commands and descriptions — do not invent target
names like "make migrate" if the Makefile only defines "db-upgrade".

Output JSON only — no markdown fences, no prose outside the JSON array.
""".strip()

MODEL_NAME: str = "claude-sonnet-4-6"
MAX_PARSE_RETRIES: int = 1
MAX_USER_MESSAGE_CHARS: int = 180_000


def build_user_message(
    repo_path: str,
    ingested_files: dict[str, str],
    *,
    hints_block: str | None = None,
) -> str:
    """Format ingested files into the user message for the API call."""
    parts = [
        f"Repository path: {repo_path}",
        f"Number of setup-relevant files: {len(ingested_files)}",
        "",
    ]
    if hints_block:
        parts.extend([hints_block, ""])
    parts.extend([
        "Analyze the following files and produce the setup step JSON array.",
        "",
    ])

    total = len("\n".join(parts))
    for path, content in sorted(ingested_files.items()):
        block = f"--- FILE: {path} ---\n{content}\n--- END FILE ---\n"
        if total + len(block) > MAX_USER_MESSAGE_CHARS:
            remaining = MAX_USER_MESSAGE_CHARS - total - 200
            if remaining > 500:
                block = (
                    f"--- FILE: {path} ---\n"
                    f"{content[:remaining]}\n"
                    f"... [truncated, {len(content) - remaining} chars omitted]\n"
                    f"--- END FILE ---\n"
                )
                parts.append(block)
            break
        parts.append(block)
        total += len(block)

    return "\n".join(parts)


def _strip_json_fences(raw: str) -> str:
    """Remove optional markdown code fences from model output."""
    text = raw.strip()
    fence_match = re.match(r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", text, re.DOTALL | re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    return text


def parse_steps_from_json(raw_json: str) -> list[SetupStep]:
    """Parse and validate the model's JSON array into SetupStep objects."""
    cleaned = _strip_json_fences(raw_json)
    data = json.loads(cleaned)

    if not isinstance(data, list):
        raise ValueError("Expected a JSON array of setup steps")

    steps: list[SetupStep] = []
    for i, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Step {i} is not a JSON object")

        for field in ("title", "description", "category"):
            if field not in item or not item[field]:
                raise ValueError(f"Step {i} missing required field: {field}")

        try:
            category = StepCategory(item["category"])
        except ValueError as exc:
            raise ValueError(f"Step {i} has invalid category: {item['category']}") from exc

        step_number = int(item.get("step_number", i))
        command = item.get("command")
        credential_name = item.get("credential_name")
        credential_instructions = item.get("credential_instructions")

        if category == StepCategory.REQUIRES_CREDENTIAL and not credential_name:
            raise ValueError(f"Step {i} requires credential_name when category is requires_credential")

        steps.append(
            SetupStep(
                step_number=step_number,
                title=str(item["title"]),
                description=str(item["description"]),
                category=category,
                command=str(command) if command else None,
                credential_name=str(credential_name) if credential_name else None,
                credential_instructions=str(credential_instructions) if credential_instructions else None,
            )
        )

    steps.sort(key=lambda s: s.step_number)
    for idx, step in enumerate(steps, start=1):
        step.step_number = idx

    return steps


def document_to_dict(document: SetupDocument) -> dict[str, Any]:
    """Serialize a SetupDocument to a JSON-friendly dict."""
    return {
        "repo_path": document.repo_path,
        "metadata": document.metadata,
        "steps": [
            {
                "step_number": s.step_number,
                "title": s.title,
                "description": s.description,
                "category": s.category.value,
                "command": s.command,
                "credential_name": s.credential_name,
                "credential_instructions": s.credential_instructions,
            }
            for s in document.steps
        ],
    }


def save_setup_document(document: SetupDocument, output_path: str) -> None:
    """Write the setup document to a JSON file (no credential values included)."""
    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(document_to_dict(document), fh, indent=2)
        fh.write("\n")


def _call_anthropic(api_key: str, user_message: str, *, repair_hint: Optional[str] = None) -> str:
    """Call Claude and return the raw text response."""
    client = anthropic.Anthropic(api_key=api_key)
    content = user_message
    if repair_hint:
        content = f"{user_message}\n\n{repair_hint}"

    response = client.messages.create(
        model=MODEL_NAME,
        max_tokens=8096,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": content}],
    )

    parts: list[str] = []
    for block in response.content:
        if block.type == "text":
            parts.append(block.text)
    return "\n".join(parts)


def generate_setup_document(
    repo_path: str,
    ingested_files: dict[str, str],
    *,
    api_key: Optional[str] = None,
) -> SetupDocument:
    """Send ingested file contents to Claude and return a validated SetupDocument."""
    resolved_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
    if not resolved_key:
        raise EnvironmentError(
            "ANTHROPIC_API_KEY is not set. Copy .env.example to .env and add your key."
        )

    if not ingested_files:
        raise ValueError("No setup-relevant files were ingested — cannot generate a setup document.")

    prioritized = ingest.prioritize_ingested_files(ingested_files)
    hints = extract_repo_hints(repo_path, ingested_files)
    hints_block = hints_summary_for_prompt(hints) if hints else None
    user_message = build_user_message(repo_path, prioritized, hints_block=hints_block)
    raw = _call_anthropic(resolved_key, user_message)

    try:
        steps = parse_steps_from_json(raw)
    except (json.JSONDecodeError, ValueError):
        repair_hint = (
            "Your previous response was not valid JSON matching the schema. "
            "Reply with ONLY a valid JSON array of setup step objects. No markdown fences."
        )
        raw = _call_anthropic(resolved_key, user_message, repair_hint=repair_hint)
        steps = parse_steps_from_json(raw)

    steps = refine_steps_with_hints(steps, hints)

    return SetupDocument(
        repo_path=repo_path,
        steps=steps,
        metadata={
            "model": MODEL_NAME,
            "ingested_file_count": len(ingested_files),
            "ingested_files": sorted(ingested_files.keys()),
            "generation_file_count": len(prioritized),
            "generation_files": sorted(prioritized.keys()),
            "repo_hints": hints,
        },
    )


def inject_demo_credential_step(document: SetupDocument) -> SetupDocument:
    """Inject a fake requires_credential step for live demo purposes."""
    demo_step = SetupStep(
        step_number=0,
        title="Provide IBM internal demo token",
        description=(
            "Demo-only step: supply a placeholder IBM internal token to exercise the "
            "credential-pause flow. Use any non-empty string — this is not a real secret."
        ),
        category=StepCategory.REQUIRES_CREDENTIAL,
        command=None,
        credential_name="IBM_INTERNAL_TOKEN",
        credential_instructions=(
            "For this demo, enter any placeholder value (e.g. 'demo-token-123'). "
            "In production, you would obtain IBM_INTERNAL_TOKEN from your team's "
            "internal credentials vault or IBM Cloud IAM service credentials."
        ),
    )

    insert_at = max(1, len(document.steps) // 2)
    new_steps = list(document.steps)
    new_steps.insert(insert_at, demo_step)

    for idx, step in enumerate(new_steps, start=1):
        step.step_number = idx

    document.steps = new_steps
    document.metadata["demo_mode"] = True
    return document
