"""Stage 0: Ingest setup-relevant files from a local repository."""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Optional

DEFAULT_SETUP_FILE_PATTERNS: list[str] = [
    "README*",
    "CONTRIBUTING*",
    ".env.example",
    ".env.sample",
    "package.json",
    "requirements.txt",
    "requirements*.txt",
    "pyproject.toml",
    "Pipfile",
    "poetry.lock",
    "pom.xml",
    "build.gradle*",
    "go.mod",
    "Cargo.toml",
    "Makefile",
    "docker-compose*.yml",
    "docker-compose*.yaml",
    "Dockerfile*",
    ".github/workflows/*",
    ".gitlab-ci.yml",
    "Jenkinsfile",
    "docs/**",
    "setup.py",
    "tox.ini",
    "justfile",
    "Justfile",
]

SKIP_DIR_NAMES: frozenset[str] = frozenset({
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    "target",
    ".idea",
    ".vscode",
    "vendor",
    ".next",
    "coverage",
    "htmlcov",
})

MAX_FILE_BYTES: int = 512 * 1024

# Highest-value paths for setup doc generation (checked before glob expansion).
PRIORITY_EXACT_PATHS: list[str] = [
    "README.md",
    "CONTRIBUTING.md",
    "DEVELOPING.md",
    "TESTING.md",
    "Makefile",
    "pyproject.toml",
    "package.json",
    "requirements.txt",
    "setup.py",
    "tox.ini",
    ".env.example",
    "docker-compose.yml",
    "docker-compose.yaml",
    "Containerfile",
    "Dockerfile",
    "docs/docs/deployment/local.md",
    "docs/docs/development/developer-onboarding.md",
    "docs/docs/development/developer-workstation.md",
    "docs/docs/development/building.md",
]

PRIORITY_PATH_KEYWORDS: tuple[str, ...] = (
    "deployment/local",
    "developer-onboarding",
    "developer-workstation",
    "building.md",
    "compose",
    "docker-compose",
)


def prioritize_ingested_files(
    ingested_files: dict[str, str],
    max_files: int = 45,
) -> dict[str, str]:
    """Select the most setup-relevant subset for LLM document generation."""
    if len(ingested_files) <= max_files:
        return ingested_files

    selected: dict[str, str] = {}
    remaining = dict(ingested_files)

    for path in PRIORITY_EXACT_PATHS:
        if path in remaining:
            selected[path] = remaining.pop(path)
        if len(selected) >= max_files:
            return selected

    ci_workflows = sorted(p for p in remaining if p.startswith(".github/workflows/"))[:5]
    for path in ci_workflows:
        selected[path] = remaining.pop(path)

    keyword_paths = sorted(
        p for p in remaining
        if any(kw in p for kw in PRIORITY_PATH_KEYWORDS)
    )[:10]
    for path in keyword_paths:
        selected[path] = remaining.pop(path)

    root_readme = sorted(
        p for p in remaining
        if Path(p).name.upper().startswith("README") and p.count("/") <= 1
    )[:3]
    for path in root_readme:
        selected[path] = remaining.pop(path)

    for path in sorted(remaining):
        if len(selected) >= max_files:
            break
        selected[path] = remaining[path]

    return selected


def _matches_pattern(rel_path: str, pattern: str) -> bool:
    """Return True if a repo-relative path matches a setup file pattern."""
    posix = rel_path.replace("\\", "/")

    if pattern.endswith("/**"):
        prefix = pattern[:-3]
        return posix == prefix or posix.startswith(f"{prefix}/")

    if "/" in pattern:
        return fnmatch.fnmatch(posix, pattern)

    name = Path(posix).name
    return fnmatch.fnmatch(name, pattern)


def _should_skip_dir(name: str) -> bool:
    return name in SKIP_DIR_NAMES


def _discover_candidate_paths(repo_root: Path, patterns: list[str]) -> list[str]:
    """Walk the repo and return sorted relative paths matching any pattern."""
    import os

    matches: set[str] = set()
    root_str = str(repo_root)

    for dirpath, dirnames, filenames in os.walk(root_str):
        dirnames[:] = [d for d in dirnames if not _should_skip_dir(d)]

        for filename in filenames:
            full = Path(dirpath) / filename
            try:
                rel = full.relative_to(repo_root).as_posix()
            except ValueError:
                continue
            if any(_matches_pattern(rel, pattern) for pattern in patterns):
                matches.add(rel)

    return sorted(matches)


def _read_text_file(path: Path) -> Optional[str]:
    """Read a file as UTF-8 text; skip binary or oversized files."""
    try:
        size = path.stat().st_size
    except OSError:
        return None

    if size > MAX_FILE_BYTES:
        return None

    try:
        data = path.read_bytes()
    except OSError:
        return None

    if b"\x00" in data[:8192]:
        return None

    return data.decode("utf-8", errors="replace")


def ingest_repo(repo_path: str | Path, extra_patterns: Optional[list[str]] = None) -> dict[str, str]:
    """Read a local repo and extract contents of setup-relevant files."""
    root = Path(repo_path).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Repository path is not a directory: {root}")

    patterns = list(DEFAULT_SETUP_FILE_PATTERNS)
    if extra_patterns:
        patterns.extend(extra_patterns)

    ingested: dict[str, str] = {}
    for rel in _discover_candidate_paths(root, patterns):
        content = _read_text_file(root / rel)
        if content is not None:
            ingested[rel] = content

    return ingested


def list_setup_candidates(repo_path: str | Path, extra_patterns: Optional[list[str]] = None) -> list[str]:
    """Return relative paths of files that would be ingested (dry-run helper)."""
    root = Path(repo_path).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Repository path is not a directory: {root}")

    patterns = list(DEFAULT_SETUP_FILE_PATTERNS)
    if extra_patterns:
        patterns.extend(extra_patterns)

    return _discover_candidate_paths(root, patterns)
