"""Checkpoint tests for the two-state workflow scraper.

These tests drive the scraper through a scripted IBM Cloud demo scenario using a
*fake* WebDriver — no Chrome, no network, no real login. That makes them safe to
run anywhere (CI, sandbox, a plane before the demo) and deterministic.

Each test maps to one demo checkpoint:

  CP1  initial state is REUSE_SESSION
  CP2  reaches the IBM Cloud console and scrapes a `doc` artifact with the right
       url / title / content
  CP3  reaches the IAM page and classifies it as an `access` artifact
  CP4  hits an SSO blocker, hands off, and resumes after the wall clears
  CP5  a full run visits every target and ends in REUSE_SESSION
  CP6  integration: artifacts persist to disk and `doc` (not `access`) artifacts
       merge into the Stage-0 ingest set
  CP7  no credential value leaks into any artifact or saved file

Run as pytest:               pytest tests/test_scraper_flow.py -v
Run as a demo report:        python tests/test_scraper_flow.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# Make repo-root modules importable whether run via pytest or directly.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import scraper
import scrape_integration
from models import LayoutKind, ScraperState


# --------------------------------------------------------------------------- #
# Fake WebDriver — scriptable pages keyed by URL.
# --------------------------------------------------------------------------- #

class _FakeBy:
    """Stand-in for selenium.webdriver.common.by.By (only attrs are used)."""
    TAG_NAME = "tag name"
    CSS_SELECTOR = "css selector"


class _FakeElement:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeDriver:
    """Minimal WebDriver double. Each page = {src, body, title}.

    `src` feeds `page_source` (text-marker matching), `body` feeds the visible
    text the scraper captures, `title` becomes the artifact name.
    """

    def __init__(self, pages: dict[str, dict[str, str]]) -> None:
        self.pages = pages
        self.url = ""

    # navigation
    def get(self, url: str) -> None:
        self.url = url

    @property
    def current_url(self) -> str:
        return self.url

    @property
    def title(self) -> str:
        return self.pages.get(self.url, {}).get("title", "")

    @property
    def page_source(self) -> str:
        return self.pages.get(self.url, {}).get("src", "")

    # element access
    def find_elements(self, by, selector):  # noqa: ANN001 - mirrors selenium
        return []  # signatures match on URL/text in these tests

    def find_element(self, by, name):  # noqa: ANN001
        return _FakeElement(self.pages.get(self.url, {}).get("body", ""))


# --------------------------------------------------------------------------- #
# Demo scenario
# --------------------------------------------------------------------------- #

CONSOLE_URL = "https://cloud.ibm.com"
IAM_URL = "https://cloud.ibm.com/iam/apikeys"
BLOCKER_URL = "https://w3id.sso.ibm.com/auth"
# Where the browser lands after a successful login (SSO redirects away from the
# w3id URL — the test must simulate that, or the blocker URL still matches).
POSTLOGIN_URL = "https://cloud.ibm.com/dashboard"

TARGETS = [CONSOLE_URL, IAM_URL, BLOCKER_URL]


def build_scenario() -> tuple[FakeDriver, dict[str, dict[str, str]]]:
    """Return a fresh FakeDriver + its mutable page table for the demo flow."""
    pages = {
        CONSOLE_URL: {
            "src": "IBM Cloud Resource list Create resource",
            "body": "Resource list. Create resource. Your IBM Cloud dashboard.",
            "title": "IBM Cloud - Resource list",
        },
        IAM_URL: {
            "src": "Service credentials API key Manage access IBM Cloud",
            "body": "API keys. Create an IBM Cloud API key from this page.",
            "title": "IBM Cloud - API keys",
        },
        # Starts as an SSO wall; the handoff callback rewrites it to look
        # authenticated, simulating the human signing in.
        BLOCKER_URL: {
            "src": "Sign in with your IBMid Password w3id",
            "body": "login",
            "title": "Log in to IBM",
        },
    }
    return FakeDriver(pages), pages


def make_session(*, auto_clear_blocker: bool = True) -> tuple[scraper.ScraperSession, FakeDriver, dict]:
    """Build a scraper session wired to the fake driver.

    `auto_clear_blocker` installs a handoff callback that simulates a successful
    human login (no input() blocking, no real browser).
    """
    # Make the scraper believe selenium is importable so body/selector paths run.
    scraper.By = _FakeBy
    scraper._SELENIUM_AVAILABLE = True

    driver, pages = build_scenario()

    def handoff(message: str, url: str) -> None:
        # Simulate the human signing in: SSO redirects the browser to a new,
        # authenticated post-login URL (the old w3id URL is left behind).
        if auto_clear_blocker and url == BLOCKER_URL:
            pages[POSTLOGIN_URL] = {
                "src": "IBM Cloud Resource list Create resource",
                # Realistic: a signed-in page still carries stray login words in
                # its menus ("Sign in to another account", "Log out"). These must
                # NOT make the page look like a blocker.
                "body": (
                    "Dashboard after login. Resource list. Create resource. "
                    "Account menu: Sign in to another account. Log out."
                ),
                "title": "IBM Cloud",
            }
            driver.get(POSTLOGIN_URL)

    session = scraper.ScraperSession(
        driver,
        on_handoff=handoff,
        poll_interval=0.02,
        handoff_timeout=1.0,
        settle_seconds=0.0,
    )
    return session, driver, pages


# --------------------------------------------------------------------------- #
# CP1 — initial state
# --------------------------------------------------------------------------- #

def test_cp1_initial_state_is_reuse_session():
    session, _, _ = make_session()
    assert session.state == ScraperState.REUSE_SESSION


# --------------------------------------------------------------------------- #
# CP2 — reaches console, scrapes a doc artifact with correct properties
# --------------------------------------------------------------------------- #

def test_cp2_console_reached_and_scraped_as_doc():
    session, driver, _ = make_session()

    driver.get(CONSOLE_URL)
    assert session.detect_layout() == LayoutKind.AUTHENTICATED, "console should look authenticated"

    artifact = session.visit(CONSOLE_URL)
    assert artifact is not None, "console visit should yield an artifact"
    assert artifact.source_url == CONSOLE_URL, "artifact must record the URL it reached"
    assert artifact.kind == "doc", "console is a doc page, not a credential page"
    assert "Resource list" in artifact.content, "scraped the visible page text"
    assert artifact.name == "ibm-cloud-resource-list", "artifact name slugged from title"
    assert CONSOLE_URL in session.result.visited_urls


# --------------------------------------------------------------------------- #
# CP3 — IAM page classified as an access artifact
# --------------------------------------------------------------------------- #

def test_cp3_iam_page_classified_as_access():
    session, driver, _ = make_session()

    artifact = session.visit(IAM_URL)
    assert artifact is not None
    assert session.matched_signature().name == "ibm_cloud_iam_credentials", "IAM signature should win"
    assert artifact.kind == "access", "IAM/credentials page is access context, not a doc"

    summary = scrape_integration.access_context_summary(session.result)
    assert summary == [{"title": "IBM Cloud - API keys", "url": IAM_URL}]


# --------------------------------------------------------------------------- #
# CP4 — blocker triggers handoff, then resumes
# --------------------------------------------------------------------------- #

def test_cp4_blocker_triggers_handoff_and_resumes():
    session, driver, _ = make_session()

    # Confirm the page is a blocker before handoff.
    driver.get(BLOCKER_URL)
    assert session.detect_layout() == LayoutKind.BLOCKER, "SSO wall should be detected as a blocker"

    artifact = session.visit(BLOCKER_URL)

    assert session.result.blockers_encountered == 1, "exactly one blocker handoff"
    assert session.state == ScraperState.REUSE_SESSION, "should return to workflow after clearing"
    assert artifact is not None, "the now-authenticated page should be scraped after handoff"
    assert "Dashboard after login" in artifact.content


def test_cp4b_blocker_times_out_when_not_cleared():
    # If the human never authenticates, bypass should give up (no crash, no scrape).
    session, driver, _ = make_session(auto_clear_blocker=False)

    artifact = session.visit(BLOCKER_URL)
    assert artifact is None, "no artifact when the blocker never clears"
    assert session.state == ScraperState.BLOCKED
    assert any("timed out" in n for n in session.result.notes)


# --------------------------------------------------------------------------- #
# CP5 — full run visits every target and ends clean
# --------------------------------------------------------------------------- #

def test_cp5_full_run_visits_all_targets():
    session, _, _ = make_session()

    result = session.run(TARGETS)

    assert result.visited_urls == TARGETS, "every target site was reached, in order"
    assert result.final_state == ScraperState.REUSE_SESSION
    assert result.blockers_encountered == 1
    # console(doc) + iam(access) + blocker-after-clear(doc) = 3 artifacts
    assert len(result.artifacts) == 3
    kinds = sorted(a.kind for a in result.artifacts)
    assert kinds == ["access", "doc", "doc"]


# --------------------------------------------------------------------------- #
# CP6 — integration: persist + merge into ingest
# --------------------------------------------------------------------------- #

def test_cp6_persist_and_merge_into_ingest(tmp_path):
    session, _, _ = make_session()
    result = session.run(TARGETS)

    written = scrape_integration.persist_artifacts(tmp_path, result)
    assert len(written) == 3, "one markdown file per artifact"
    assert all(p.exists() and p.suffix == ".md" for p in written)

    ingest = {"README.md": "original repo readme"}
    merged = scrape_integration.merge_into_ingest(ingest, result)
    # original key preserved; only doc artifacts merged (access excluded)
    assert "README.md" in merged
    doc_count = sum(1 for a in result.artifacts if a.kind == "doc")
    assert len(merged) == len(ingest) + doc_count
    assert not any("api-keys" in k for k in merged), "access page must NOT enter the LLM ingest set"


# --------------------------------------------------------------------------- #
# CP7 — no credential leakage
# --------------------------------------------------------------------------- #

def test_cp7_no_credential_leak(tmp_path):
    session, _, _ = make_session()
    result = session.run(TARGETS)

    # Artifacts hold visible text only — assert no password/secret-ish tokens
    # that a credential value would contain leaked into captured content.
    banned = ("password=", "secret=", "bearer ", "set-cookie", "apikey=")
    for artifact in result.artifacts:
        low = artifact.content.lower()
        assert not any(b in low for b in banned), f"leak in {artifact.name}"

    # And nothing leaks into the files written to disk.
    for path in scrape_integration.persist_artifacts(tmp_path, result):
        low = path.read_text(encoding="utf-8").lower()
        assert not any(b in low for b in banned)


# --------------------------------------------------------------------------- #
# CP8 — regression: authenticated page with stray login text must NOT block
# --------------------------------------------------------------------------- #

def test_cp8_authenticated_page_with_login_words_is_not_a_blocker():
    """Reproduces the 'scraper won't resume after sign-in' bug.

    A signed-in IBM Cloud page whose body still contains 'Sign in' / 'Log out'
    must be detected as AUTHENTICATED — otherwise bypass_sequence polls forever.
    """
    scraper.By = _FakeBy
    scraper._SELENIUM_AVAILABLE = True

    signed_in_url = "https://cloud.ibm.com/unifiedsupport/overview"
    pages = {
        signed_in_url: {
            "src": "huge bundle with hidden Sign in Password Log in strings",
            "body": (
                "IBM Cloud. Resource list. Create resource. "
                "Top nav: Sign in to another account. Log out. Manage account."
            ),
            "title": "IBM Cloud - Support",
        }
    }
    driver = FakeDriver(pages)
    session = scraper.ScraperSession(driver, settle_seconds=0.0)
    driver.get(signed_in_url)

    assert session.detect_layout() == LayoutKind.AUTHENTICATED, (
        "signed-in page with stray login words was misread as a blocker"
    )


def test_cp8b_real_login_url_still_detected_as_blocker():
    """The fix must not weaken real blocker detection: a w3id SSO URL still blocks."""
    scraper.By = _FakeBy
    scraper._SELENIUM_AVAILABLE = True

    pages = {BLOCKER_URL: {"src": "", "body": "Sign in with your IBMid", "title": "Log in"}}
    driver = FakeDriver(pages)
    session = scraper.ScraperSession(driver, settle_seconds=0.0)
    driver.get(BLOCKER_URL)

    assert session.detect_layout() == LayoutKind.BLOCKER


# --------------------------------------------------------------------------- #
# Standalone demo report (no pytest required)
# --------------------------------------------------------------------------- #

def _run_report() -> int:
    checks = [
        ("CP1  initial state = REUSE_SESSION", test_cp1_initial_state_is_reuse_session),
        ("CP2  reached IBM Cloud console + scraped doc", test_cp2_console_reached_and_scraped_as_doc),
        ("CP3  reached IAM page + classified as access", test_cp3_iam_page_classified_as_access),
        ("CP4  blocker -> handoff -> resumed", test_cp4_blocker_triggers_handoff_and_resumes),
        ("CP4b blocker timeout handled safely", test_cp4b_blocker_times_out_when_not_cleared),
        ("CP5  full run visited all targets", test_cp5_full_run_visits_all_targets),
    ]
    # tmp_path-based checks: run against a throwaway dir.
    import tempfile

    def _with_tmp(fn):
        def wrapped():
            with tempfile.TemporaryDirectory() as d:
                fn(Path(d))
        return wrapped

    checks.append(("CP6  persisted + merged into ingest", _with_tmp(test_cp6_persist_and_merge_into_ingest)))
    checks.append(("CP7  no credential leak", _with_tmp(test_cp7_no_credential_leak)))
    checks.append(("CP8  signed-in page w/ login words != blocker", test_cp8_authenticated_page_with_login_words_is_not_a_blocker))
    checks.append(("CP8b real SSO URL still blocks", test_cp8b_real_login_url_still_detected_as_blocker))

    print("\nScraper demo checkpoints")
    print("=" * 60)
    failed = 0
    for label, fn in checks:
        try:
            fn()
            print(f"  PASS  {label}")
        except AssertionError as exc:
            failed += 1
            print(f"  FAIL  {label}\n          {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  ERROR {label}\n          {type(exc).__name__}: {exc}")
    print("=" * 60)
    total = len(checks)
    print(f"{total - failed}/{total} checkpoints passed.\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run_report())
