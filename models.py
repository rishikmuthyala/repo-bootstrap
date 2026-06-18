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


# --------------------------------------------------------------------------- #
# Browser-automation (Selenium) layer
# --------------------------------------------------------------------------- #


class ScraperState(str, Enum):
    """The two operating states of the workflow scraper.

    REUSE_SESSION — a valid (persisted) browser session is in effect and a known
        authenticated layout (e.g. IBM Cloud) is on screen, so the scraper can
        keep collecting setup docs / access info automatically.
    BLOCKED — the scraper is parked in front of a login / SSO / MFA wall and
        cannot proceed without a human. It hands the live browser to the user,
        waits for them to authenticate, then returns to REUSE_SESSION.
    """

    REUSE_SESSION = "reuse_session"
    BLOCKED = "blocked"


class LayoutKind(str, Enum):
    """Classification of the page currently loaded in the browser."""

    AUTHENTICATED = "authenticated"  # a known, signed-in layout — keep scraping
    BLOCKER = "blocker"              # a login / SSO / MFA wall — needs the human
    UNKNOWN = "unknown"             # not recognised — treat conservatively


@dataclass
class ScrapedArtifact:
    """A single document/page captured by the scraper.

    `content` holds visible page text only — never raw credentials, tokens, or
    cookies. `source_url` is recorded so the provenance is auditable.
    """

    name: str
    source_url: str
    content: str
    kind: str = "doc"  # "doc" (setup text) or "access" (credential context)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ScrapeResult:
    """Outcome of a full scraper run."""

    artifacts: list[ScrapedArtifact] = field(default_factory=list)
    final_state: ScraperState = ScraperState.REUSE_SESSION
    visited_urls: list[str] = field(default_factory=list)
    blockers_encountered: int = 0
    notes: list[str] = field(default_factory=list)
