"""Tests for the no-API heuristic analyzer + plan builder used by guided mode."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import heuristic_plan
from models import StepCategory


def _python_repo(tmp_path: Path) -> dict[str, str]:
    (tmp_path / "README.md").write_text("# demo\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("requests\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text(
        "PORT=8080\nWATSONX_API_KEY=replace-me\nDATABASE_URL=postgres://x\n",
        encoding="utf-8",
    )
    return {
        "README.md": "# demo",
        "requirements.txt": "requests",
        ".env.example": "PORT=8080\nWATSONX_API_KEY=replace-me\nDATABASE_URL=postgres://x",
    }


def test_analyze_detects_stack_and_credentials(tmp_path):
    ingested = _python_repo(tmp_path)
    info = heuristic_plan.analyze_repo(str(tmp_path), ingested)

    assert "Python" in info["languages"]
    assert info["repo_name"] == tmp_path.name
    assert "WATSONX_API_KEY" in info["credentials"]
    # DATABASE_URL is config, not a secret-looking key -> not a credential.
    assert "DATABASE_URL" not in info["credentials"]
    assert any("Credentials for" in r for r in info["requirements"])


def test_build_document_categories(tmp_path):
    ingested = _python_repo(tmp_path)
    doc = heuristic_plan.build_heuristic_document(str(tmp_path), ingested)

    titles = [s.title for s in doc.steps]
    assert any("virtual environment" in t.lower() for t in titles)

    # Env copy must be needs_confirmation (it can overwrite config).
    env_step = next(s for s in doc.steps if "environment configuration" in s.title.lower())
    assert env_step.category == StepCategory.NEEDS_CONFIRMATION

    # Watsonx key must be a requires_credential step with IBM how-to instructions.
    cred_step = next(s for s in doc.steps if s.credential_name == "WATSONX_API_KEY")
    assert cred_step.category == StepCategory.REQUIRES_CREDENTIAL
    assert "cloud.ibm.com" in (cred_step.credential_instructions or "")

    # Steps are sequentially numbered.
    assert [s.step_number for s in doc.steps] == list(range(1, len(doc.steps) + 1))


def test_document_schema_matches_llm_path(tmp_path):
    ingested = _python_repo(tmp_path)
    doc = heuristic_plan.build_heuristic_document(str(tmp_path), ingested)
    # Same shape the executor/export expect.
    assert doc.repo_path
    assert doc.metadata.get("source") == "heuristic_plan"
    for s in doc.steps:
        assert s.title and s.description and s.category in StepCategory


def test_empty_repo_gets_readme_fallback(tmp_path):
    doc = heuristic_plan.build_heuristic_document(str(tmp_path), {})
    assert len(doc.steps) == 1
    assert "readme" in doc.steps[0].title.lower()
