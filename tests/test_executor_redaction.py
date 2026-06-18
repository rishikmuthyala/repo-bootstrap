"""Regression tests: secret values must never reach StepResult.output.

The executor writes generated dev secrets (e.g. JWT_SECRET_KEY from init_secrets)
into .env, but their raw values must not appear in the terminal results table or
in execution-state.json. `redact_secrets` enforces that.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import executor


SECRET_SAMPLE = (
    "[auto] ran init_secrets\n"
    "JWT_SECRET_KEY=tId__LwjLQqzoB1jw2P5cGs6p1LUNDtKV8rSHvkJuHY\n"
    "AUTH_ENCRYPTION_SECRET=kMnb9u-MPMLdlNBtxx_jRP-jCa-4s-rndMB7Jm\n"
    "export WATSONX_API_KEY=abc123-real-key\n"
    "DATABASE_URL=postgres://localhost:5432/app\n"
    "Done."
)


def test_secret_values_are_redacted():
    out = executor.redact_secrets(SECRET_SAMPLE)
    for leaked in ("tId__LwjLQqzoB1jw2P5cGs6p1LUNDtKV8rSHvkJuHY",
                   "kMnb9u-MPMLdlNBtxx_jRP-jCa-4s-rndMB7Jm",
                   "abc123-real-key"):
        assert leaked not in out, f"secret leaked: {leaked}"
    assert out.count("***redacted***") == 3


def test_non_secrets_preserved():
    out = executor.redact_secrets(SECRET_SAMPLE)
    assert "postgres://localhost:5432/app" in out, "non-secret was over-redacted"
    assert "Done." in out
    assert "[auto] ran init_secrets" in out


def test_redact_handles_empty_and_none():
    assert executor.redact_secrets("") == ""
    assert executor.redact_secrets(None) is None


def test_colon_separated_secrets_redacted():
    out = executor.redact_secrets("api_token: super-secret-value")
    assert "super-secret-value" not in out
    assert "***redacted***" in out
