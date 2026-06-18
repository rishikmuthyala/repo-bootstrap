"""Shared data models for repo-bootstrap setup steps and results."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class StepCategory(str, Enum):
    """Exactly one category per setup step — governs executor behavior."""

    SAFE_AUTOMATE = "safe_automate"
    NEEDS_CONFIRMATION = "needs_confirmation"
    REQUIRES_CREDENTIAL = "requires_credential"


@dataclass
class SetupStep:
    """A single ordered step in the generated setup document."""

    step_number: int
    title: str
    description: str
    category: StepCategory
    command: Optional[str] = None
    credential_name: Optional[str] = None
    credential_instructions: Optional[str] = None


@dataclass
class StepResult:
    """Outcome of executing one setup step."""

    step_number: int
    title: str
    category: StepCategory
    status: str  # e.g. "success", "failed", "skipped", "pending_user"
    output: Optional[str] = None
    error: Optional[str] = None


@dataclass
class VerificationCheck:
    """A single post-setup health check."""

    name: str
    description: str
    command: Optional[str] = None


@dataclass
class VerificationResult:
    """Outcome of one verification check."""

    name: str
    status: str  # "pass", "fail", "skipped"
    output: Optional[str] = None
    error: Optional[str] = None


@dataclass
class SetupDocument:
    """Full generated setup plan for a repository."""

    repo_path: str
    steps: list[SetupStep] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
