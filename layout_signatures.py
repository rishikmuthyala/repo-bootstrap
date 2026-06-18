"""DOM/CSS signatures for recognising page layouts during scraping.

Everything brittle about "what does this page look like" lives here so it can be
tuned quickly (e.g. live at the hackathon) without touching the state machine.

Two signature families:
  * AUTHENTICATED_SIGNATURES — components that mean "we're signed in on a known
    page (IBM Cloud and friends); keep scraping."
  * BLOCKER_SIGNATURES — login / SSO / MFA walls that mean "park and hand off to
    the human."

A signature is matched if ANY of its CSS selectors are present, OR any of its
url_substrings appear in the current URL, OR any of its text_markers appear in
the page's visible text. Matching is intentionally permissive — a single hit is
enough — because these portals change often and we prefer to detect a blocker
than to barrel through one.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from models import LayoutKind


@dataclass(frozen=True)
class LayoutSignature:
    """One recognisable layout. Matched on selectors, URL, or visible text."""

    name: str
    kind: LayoutKind
    css_selectors: tuple[str, ...] = field(default_factory=tuple)
    url_substrings: tuple[str, ...] = field(default_factory=tuple)
    text_markers: tuple[str, ...] = field(default_factory=tuple)


# --------------------------------------------------------------------------- #
# Authenticated / known layouts — safe to continue scraping through.
# --------------------------------------------------------------------------- #

# NOTE: the more specific IAM/credential signature is listed FIRST so that, on a
# page matching both it and the generic console shell, `matched_signature`
# returns the access-credential one (and the artifact is tagged kind="access").
IBM_CLOUD_SIGNATURES: tuple[LayoutSignature, ...] = (
    LayoutSignature(
        name="ibm_cloud_iam_credentials",
        kind=LayoutKind.AUTHENTICATED,
        css_selectors=("[data-testid='service-credentials']",),
        url_substrings=("cloud.ibm.com/iam", "/resource/", "service_credentials"),
        text_markers=("Service credentials", "API key", "Manage access"),
    ),
    LayoutSignature(
        name="ibm_cloud_console_shell",
        kind=LayoutKind.AUTHENTICATED,
        css_selectors=(
            "[data-testid='shell-header']",
            "header.bx--header",
            ".pal--shell-header",
            "[class*='ShellHeader']",
        ),
        url_substrings=("cloud.ibm.com",),
        text_markers=("Resource list", "IBM Cloud", "Create resource"),
    ),
)

# Generic authenticated app shells (Carbon-based internal tools, dashboards).
GENERIC_AUTHENTICATED_SIGNATURES: tuple[LayoutSignature, ...] = (
    LayoutSignature(
        name="carbon_app_shell",
        kind=LayoutKind.AUTHENTICATED,
        css_selectors=(".bx--header", ".cds--header", "nav[aria-label='Side navigation']"),
    ),
    LayoutSignature(
        name="logged_in_avatar",
        kind=LayoutKind.AUTHENTICATED,
        css_selectors=(
            "[data-testid='user-menu']",
            "button[aria-label*='profile' i]",
            "img[alt*='avatar' i]",
        ),
    ),
)

AUTHENTICATED_SIGNATURES: tuple[LayoutSignature, ...] = (
    IBM_CLOUD_SIGNATURES + GENERIC_AUTHENTICATED_SIGNATURES
)


# --------------------------------------------------------------------------- #
# Blocker layouts — login / SSO / MFA walls. Hand off to the human.
# --------------------------------------------------------------------------- #

BLOCKER_SIGNATURES: tuple[LayoutSignature, ...] = (
    LayoutSignature(
        name="ibm_w3id_sso",
        kind=LayoutKind.BLOCKER,
        css_selectors=("form[name='login']", "#login-form", "input[name='pwd']"),
        url_substrings=("w3id.sso.ibm.com", "idaas.iam.ibm.com", "login.ibm.com"),
        text_markers=("Log in to IBM", "w3id", "Sign in with your IBMid"),
    ),
    LayoutSignature(
        name="generic_password_login",
        kind=LayoutKind.BLOCKER,
        css_selectors=(
            "input[type='password']",
            "form[action*='login' i]",
            "form[action*='signin' i]",
        ),
        url_substrings=("/login", "/signin", "/authorize", "/oauth"),
        text_markers=("Sign in", "Log in", "Password"),
    ),
    LayoutSignature(
        name="mfa_challenge",
        kind=LayoutKind.BLOCKER,
        css_selectors=(
            "input[autocomplete='one-time-code']",
            "input[name*='otp' i]",
            "[data-testid='mfa-challenge']",
        ),
        text_markers=(
            "Verification code",
            "two-factor",
            "Two-step verification",
            "Authenticator",
        ),
    ),
    LayoutSignature(
        name="vpn_or_access_denied",
        kind=LayoutKind.BLOCKER,
        url_substrings=("vpn", "access-denied", "forbidden"),
        text_markers=(
            "Access denied",
            "You must be on the corporate network",
            "VPN required",
            "403 Forbidden",
        ),
    ),
)


ALL_SIGNATURES: tuple[LayoutSignature, ...] = AUTHENTICATED_SIGNATURES + BLOCKER_SIGNATURES
