"""Two-state workflow scraper.

State machine
-------------
    REUSE_SESSION  ──(blocker detected)──▶  BLOCKED
         ▲                                     │
         └──────(human authenticates)──────────┘

* ``REUSE_SESSION`` (State A): a persisted browser session is in effect. When
  ``detect_layout`` recognises a known authenticated layout (IBM Cloud, internal
  Carbon apps), ``reuse_credentials_sequence`` scrapes the page and we keep going.
* ``BLOCKED`` (State B): the page is a login / SSO / MFA wall. ``bypass_sequence``
  parks the scraper, hands the *live* browser to the human to authenticate, and
  polls until the wall clears; ``return_to_workflow`` then flips back to
  REUSE_SESSION and resumes where we left off.

The "bypass" here is deliberately a *human handoff*, not an attempt to defeat an
auth control: we wait for the user to sign in themselves, then reuse the session
the browser now holds. No credential value is ever read, typed, or logged by this
module — we only capture visible page text.
"""

from __future__ import annotations

import time
from typing import Callable, Optional, Sequence

from layout_signatures import (
    AUTHENTICATED_SIGNATURES,
    BLOCKER_SIGNATURES,
    IBM_CLOUD_SIGNATURES,
    LayoutSignature,
)
from models import LayoutKind, ScrapedArtifact, ScraperState, ScrapeResult

try:  # pragma: no cover - import guard, mirrors browser_session
    from selenium.webdriver.common.by import By

    _SELENIUM_AVAILABLE = True
except ImportError:  # pragma: no cover
    By = None  # type: ignore[assignment]
    _SELENIUM_AVAILABLE = False


# Callback invoked when a blocker needs the human. Receives a short message and
# the current URL; returns nothing. main.py supplies a rich-styled version.
HandoffCallback = Callable[[str, str], None]

DEFAULT_POLL_INTERVAL: float = 3.0
DEFAULT_HANDOFF_TIMEOUT: float = 300.0
DEFAULT_SETTLE_SECONDS: float = 1.5

# IAM / service-credential pages are where a human obtains a secret. We tag pages
# that match these as "access" context (the *location* of a credential), never
# the secret itself.
_ACCESS_SIGNATURE_NAMES = {s.name for s in IBM_CLOUD_SIGNATURES if "iam" in s.name or "credential" in s.name}


def _default_handoff(message: str, url: str) -> None:
    """Plain-stdout fallback handoff prompt (main.py overrides with rich)."""
    print("\n" + "=" * 70)
    print("[BLOCKER] Human action needed to continue the scraper.")
    print(message)
    print(f"Current page: {url}")
    print("Authenticate in the open browser window, then press Enter here.")
    print("=" * 70)
    try:
        input()
    except EOFError:
        pass


class ScraperSession:
    """Drives a Selenium WebDriver through the two-state scraping workflow."""

    def __init__(
        self,
        driver,
        *,
        on_handoff: Optional[HandoffCallback] = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        handoff_timeout: float = DEFAULT_HANDOFF_TIMEOUT,
        settle_seconds: float = DEFAULT_SETTLE_SECONDS,
    ) -> None:
        self.driver = driver
        self.state: ScraperState = ScraperState.REUSE_SESSION
        self.result = ScrapeResult()
        self._on_handoff = on_handoff or _default_handoff
        self._poll_interval = poll_interval
        self._handoff_timeout = handoff_timeout
        self._settle_seconds = settle_seconds

    # ----------------------------------------------------------------- #
    # Layout detection
    # ----------------------------------------------------------------- #

    def _current_url(self) -> str:
        try:
            return self.driver.current_url or ""
        except Exception:  # noqa: BLE001
            return ""

    def _page_text_lower(self) -> str:
        """Lowercased *visible* body text for marker matching.

        We deliberately use the rendered body text, NOT page_source: a signed-in
        page's raw HTML is full of hidden 'Sign in' / 'Password' strings (account
        menus, analytics bundles, hidden forms) that would otherwise make every
        authenticated page look like a login blocker — which stalls the resume.
        """
        try:
            body = self.driver.find_element(By.TAG_NAME, "body")
            text = body.text or ""
            if text.strip():
                return text.lower()
        except Exception:  # noqa: BLE001
            pass
        # Fallback for pages that expose no body text (rare SPAs).
        try:
            return (self.driver.page_source or "").lower()
        except Exception:  # noqa: BLE001
            return ""

    def _selector_present(self, selector: str, *, require_visible: bool = False) -> bool:
        if not _SELENIUM_AVAILABLE:
            return False
        try:
            elements = self.driver.find_elements(By.CSS_SELECTOR, selector)
        except Exception:  # noqa: BLE001
            return False
        if not elements:
            return False
        if not require_visible:
            return True
        for el in elements:
            try:
                if el.is_displayed():
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    @staticmethod
    def _url_hit(sig: LayoutSignature, url: str) -> bool:
        return any(sub.lower() in url.lower() for sub in sig.url_substrings)

    @staticmethod
    def _text_hit(sig: LayoutSignature, text_lower: str) -> bool:
        return any(marker.lower() in text_lower for marker in sig.text_markers)

    def _blocker_strong(self, sig: LayoutSignature, url: str) -> bool:
        """Strong blocker evidence: a known SSO/login URL or a *visible* form field.

        Text-only matches (the words 'sign in', 'password', ...) are NOT strong —
        they appear on plenty of authenticated pages and must not trigger a handoff
        on their own.
        """
        if self._url_hit(sig, url):
            return True
        return any(self._selector_present(sel, require_visible=True) for sel in sig.css_selectors)

    def _auth_match(self, sig: LayoutSignature, url: str, text_lower: str) -> bool:
        """Authenticated layouts match on URL, visible text, or a present selector."""
        if self._url_hit(sig, url) or self._text_hit(sig, text_lower):
            return True
        return any(self._selector_present(sel) for sel in sig.css_selectors)

    def matched_signature(self) -> Optional[LayoutSignature]:
        """Return the signature describing the current page.

        Resolution order (chosen so resume works after login):
          1. A *strong* blocker (real login URL or visible login/MFA field) wins —
             we hand off rather than scrape a sign-in wall.
          2. Otherwise an authenticated layout wins — a signed-in shell beats any
             stray login text on the page.
          3. Only if nothing authenticated matches do we fall back to a weak,
             text-only blocker signal.
        """
        url = self._current_url()
        text_lower = self._page_text_lower()

        for sig in BLOCKER_SIGNATURES:
            if self._blocker_strong(sig, url):
                return sig
        for sig in AUTHENTICATED_SIGNATURES:
            if self._auth_match(sig, url, text_lower):
                return sig
        for sig in BLOCKER_SIGNATURES:
            if self._text_hit(sig, text_lower):
                return sig
        return None

    def detect_layout(self) -> LayoutKind:
        """Classify the current page as AUTHENTICATED, BLOCKER, or UNKNOWN."""
        sig = self.matched_signature()
        return sig.kind if sig else LayoutKind.UNKNOWN

    # ----------------------------------------------------------------- #
    # State A — reuse the credentials (scrape through known layouts)
    # ----------------------------------------------------------------- #

    def reuse_credentials_sequence(self) -> Optional[ScrapedArtifact]:
        """Capture the current authenticated page into a ScrapedArtifact.

        Called when ``detect_layout`` recognises the IBM Cloud (or other known)
        layout. Records visible page text only — never tokens or cookies.
        """
        self.state = ScraperState.REUSE_SESSION
        url = self._current_url()
        sig = self.matched_signature()
        kind = "access" if (sig and sig.name in _ACCESS_SIGNATURE_NAMES) else "doc"

        try:
            body = self.driver.find_element(By.TAG_NAME, "body")
            content = body.text or ""
        except Exception:  # noqa: BLE001
            content = ""

        try:
            title = self.driver.title or url
        except Exception:  # noqa: BLE001
            title = url

        if not content.strip():
            self.result.notes.append(f"No visible text captured at {url}")
            return None

        artifact = ScrapedArtifact(
            name=_slugify(title) or "page",
            source_url=url,
            content=content,
            kind=kind,
            metadata={"layout": sig.name if sig else "unknown", "title": title},
        )
        self.result.artifacts.append(artifact)
        return artifact

    # ----------------------------------------------------------------- #
    # State B — blocker handling (human handoff) and return
    # ----------------------------------------------------------------- #

    def bypass_sequence(self) -> bool:
        """Handle a blocker by handing the live browser to the human.

        Transitions to BLOCKED, invokes the handoff callback, then polls
        ``detect_layout`` until the blocker clears or ``handoff_timeout`` is hit.
        Returns True if the blocker cleared (caller should resume), False on
        timeout. This function never types credentials — the human authenticates.
        """
        self.state = ScraperState.BLOCKED
        self.result.blockers_encountered += 1
        url = self._current_url()
        sig = self.matched_signature()
        label = sig.name if sig else "unknown blocker"
        self.result.notes.append(f"Blocked by '{label}' at {url}")

        self._on_handoff(
            f"Detected a sign-in / access wall ({label}). Complete it yourself in "
            "the browser; the scraper will continue automatically once it clears.",
            url,
        )

        deadline = time.monotonic() + self._handoff_timeout
        while time.monotonic() < deadline:
            if self.detect_layout() != LayoutKind.BLOCKER:
                return self.return_to_workflow()
            time.sleep(self._poll_interval)

        self.result.notes.append(f"Handoff timed out at {url}")
        return False

    def return_to_workflow(self) -> bool:
        """Flip back from BLOCKED to REUSE_SESSION once a blocker has cleared."""
        self.state = ScraperState.REUSE_SESSION
        self.result.notes.append(f"Cleared blocker; resuming at {self._current_url()}")
        return True

    # ----------------------------------------------------------------- #
    # Driver loop
    # ----------------------------------------------------------------- #

    def visit(self, url: str) -> Optional[ScrapedArtifact]:
        """Navigate to a URL and branch on the detected layout.

        On a blocker, runs ``bypass_sequence`` and (if cleared) re-detects so the
        now-authenticated page gets scraped.
        """
        try:
            self.driver.get(url)
        except Exception as exc:  # noqa: BLE001
            self.result.notes.append(f"Navigation failed for {url}: {exc}")
            return None

        if url not in self.result.visited_urls:
            self.result.visited_urls.append(url)
        time.sleep(self._settle_seconds)

        layout = self.detect_layout()
        if layout == LayoutKind.BLOCKER:
            if not self.bypass_sequence():
                return None  # still blocked after timeout — skip this target
            layout = self.detect_layout()

        if layout == LayoutKind.AUTHENTICATED:
            return self.reuse_credentials_sequence()

        # UNKNOWN: capture conservatively but flag it for review.
        self.result.notes.append(f"Unrecognised layout at {url}; captured as-is.")
        return self.reuse_credentials_sequence()

    def run(self, targets: Sequence[str]) -> ScrapeResult:
        """Visit each target URL in order and return the accumulated result."""
        for url in targets:
            self.visit(url)
        self.result.final_state = self.state
        return self.result


def _slugify(value: str) -> str:
    """Filesystem-safe slug for artifact names."""
    keep = []
    for ch in value.strip().lower():
        if ch.isalnum():
            keep.append(ch)
        elif ch in (" ", "-", "_", "/"):
            keep.append("-")
    slug = "".join(keep).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug[:60]


def run_scraper(
    driver,
    targets: Sequence[str],
    *,
    on_handoff: Optional[HandoffCallback] = None,
    handoff_timeout: float = DEFAULT_HANDOFF_TIMEOUT,
) -> ScrapeResult:
    """Convenience wrapper: build a session, run the targets, return the result."""
    session = ScraperSession(
        driver,
        on_handoff=on_handoff,
        handoff_timeout=handoff_timeout,
    )
    return session.run(targets)
