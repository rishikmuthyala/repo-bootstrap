"""Selenium WebDriver lifecycle for the workflow scraper.

The driver is pointed at a *persistent* Chrome ``user-data-dir`` living under
``<repo>/.repo-bootstrap/browser-profile/``. Because the profile survives across
runs, cookies and SSO sessions established once (when the human authenticates
during a ``bypass_sequence``) are reused on the next run — this is the
"reuse the credentials" half of the two-state design.

Security notes:
  * This module never reads, writes, or logs raw credential values. The browser
    profile owns the session; we only point Chrome at the directory.
  * The profile directory is git-ignored (see ``.gitignore``) so session state
    is never committed.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Iterator, Optional

# Selenium is an optional dependency: the rest of repo-bootstrap works without a
# browser. We import lazily so a missing install only fails the --scrape path.
try:  # pragma: no cover - import guard
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options as ChromeOptions
    from selenium.webdriver.remote.webdriver import WebDriver

    _SELENIUM_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only without selenium
    webdriver = None  # type: ignore[assignment]
    ChromeOptions = None  # type: ignore[assignment]
    WebDriver = object  # type: ignore[assignment,misc]
    _SELENIUM_AVAILABLE = False


DEFAULT_PAGE_LOAD_TIMEOUT: int = 45
DEFAULT_WINDOW_SIZE: tuple[int, int] = (1280, 1024)


class BrowserUnavailableError(RuntimeError):
    """Raised when the scraper is requested but Selenium/Chrome is not usable."""


def selenium_available() -> bool:
    """Return True if the selenium package imported successfully."""
    return _SELENIUM_AVAILABLE


def profile_dir_for_repo(repo_path: str | Path) -> Path:
    """Return the persistent Chrome profile directory for a repo."""
    return Path(repo_path).resolve() / ".repo-bootstrap" / "browser-profile"


def _build_chrome_options(
    profile_dir: Path,
    *,
    headless: bool,
) -> "ChromeOptions":
    """Assemble Chrome options bound to the persistent profile.

    Headless is *off* by default for the scraper: when we hit a blocker we need a
    visible window so the human can complete the login handoff.
    """
    options = ChromeOptions()
    options.add_argument(f"--user-data-dir={profile_dir}")
    options.add_argument(f"--window-size={DEFAULT_WINDOW_SIZE[0]},{DEFAULT_WINDOW_SIZE[1]}")
    # Reduce automation fingerprinting noise; this is our own browser session.
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--no-first-run")
    options.add_argument("--no-default-browser-check")
    if headless:
        options.add_argument("--headless=new")
    return options


def build_driver(
    repo_path: str | Path,
    *,
    headless: bool = False,
    page_load_timeout: int = DEFAULT_PAGE_LOAD_TIMEOUT,
) -> "WebDriver":
    """Create a Chrome WebDriver using the repo's persistent profile.

    Raises BrowserUnavailableError if Selenium isn't installed or Chrome can't
    be launched, so callers can degrade gracefully instead of crashing.
    """
    if not _SELENIUM_AVAILABLE:
        raise BrowserUnavailableError(
            "Selenium is not installed. Run `pip install selenium` (and ensure "
            "Google Chrome + a matching chromedriver are available) to use --scrape."
        )

    profile_dir = profile_dir_for_repo(repo_path)
    profile_dir.mkdir(parents=True, exist_ok=True)
    options = _build_chrome_options(profile_dir, headless=headless)

    try:
        driver = webdriver.Chrome(options=options)
    except Exception as exc:  # noqa: BLE001 - surface any launch failure uniformly
        raise BrowserUnavailableError(
            f"Could not launch Chrome WebDriver: {exc}. Check that Google Chrome "
            "and a compatible chromedriver are installed and on PATH."
        ) from exc

    with contextlib.suppress(Exception):
        driver.set_page_load_timeout(page_load_timeout)
    return driver


@contextlib.contextmanager
def browser_session(
    repo_path: str | Path,
    *,
    headless: bool = False,
    page_load_timeout: int = DEFAULT_PAGE_LOAD_TIMEOUT,
) -> Iterator["WebDriver"]:
    """Context manager yielding a driver and guaranteeing teardown.

    Usage::

        with browser_session(repo_path) as driver:
            driver.get(url)
            ...
    """
    driver: Optional["WebDriver"] = None
    try:
        driver = build_driver(
            repo_path,
            headless=headless,
            page_load_timeout=page_load_timeout,
        )
        yield driver
    finally:
        if driver is not None:
            with contextlib.suppress(Exception):
                driver.quit()
