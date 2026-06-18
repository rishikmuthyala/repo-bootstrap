"""End-to-end automated workflow: generate instructions → execute → verify → export guide."""

from __future__ import annotations

from pathlib import Path


def default_doc_path(repo_path: str | Path) -> Path:
    return Path(repo_path).resolve() / ".repo-bootstrap" / "setup-doc.json"


def should_use_cached_doc(repo_path: str | Path, *, regenerate: bool) -> bool:
    """Use existing setup doc unless user asked to regenerate."""
    if regenerate:
        return False
    return default_doc_path(repo_path).is_file()


def workflow_output_paths(repo_path: str | Path) -> dict[str, Path]:
    base = Path(repo_path).resolve() / ".repo-bootstrap"
    return {
        "json": base / "setup-doc.json",
        "html": base / "setup-guide.html",
        "pdf": base / "setup-guide.pdf",
        "markdown": base / "SETUP.md",
        "state": base / "execution-state.json",
    }
