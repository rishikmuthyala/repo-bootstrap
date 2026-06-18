"""Persist execution progress for --resume support."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from models import SetupStep, StepCategory, StepResult


def state_path_for_repo(repo_path: str) -> Path:
    return Path(repo_path) / ".repo-bootstrap" / "execution-state.json"


def load_execution_state(repo_path: str) -> dict[str, Any]:
    path = state_path_for_repo(repo_path)
    if not path.is_file():
        return {"completed_step_numbers": [], "results": []}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def save_execution_state(repo_path: str, completed: list[int], results: list[StepResult]) -> None:
    path = state_path_for_repo(repo_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "completed_step_numbers": completed,
        "results": [
            {
                "step_number": r.step_number,
                "title": r.title,
                "category": r.category.value,
                "status": r.status,
                "output": r.output,
                "error": r.error,
            }
            for r in results
        ],
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")


def clear_execution_state(repo_path: str) -> None:
    path = state_path_for_repo(repo_path)
    if path.is_file():
        path.unlink()


def filter_steps_for_resume(steps: list[SetupStep], repo_path: str, *, resume: bool) -> tuple[list[SetupStep], list[StepResult]]:
    """Return steps to run and prior results when resuming."""
    if not resume:
        clear_execution_state(repo_path)
        return steps, []

    state = load_execution_state(repo_path)
    completed = set(state.get("completed_step_numbers", []))
    prior: list[StepResult] = []
    for item in state.get("results", []):
        prior.append(
            StepResult(
                step_number=int(item["step_number"]),
                title=item["title"],
                category=StepCategory(item["category"]),
                status=item["status"],
                output=item.get("output"),
                error=item.get("error"),
            )
        )

    remaining = [s for s in steps if s.step_number not in completed]
    return remaining, prior
