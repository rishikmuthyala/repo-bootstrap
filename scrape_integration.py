"""Bridge between the Selenium scraper and the Stage 0/1/2 pipeline.

Responsibilities:
  * Persist scraped docs to ``<repo>/.repo-bootstrap/scraped/`` (auditable, and
    so they survive the run).
  * Merge scraped doc text into the Stage 0 ``ingested_files`` dict so Stage 1's
    LLM sees it with no special-casing.
  * Summarise "access" artifacts (IAM/credential pages the human landed on) into
    plain context that Stage 2 can attach to requires_credential steps — the
    *location* of a secret, never the secret value.

Nothing here ever writes a credential value: artifacts hold visible page text
only, and access summaries record URLs/titles, not secrets.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from models import ScrapedArtifact, ScrapeResult

SCRAPED_SUBDIR = ".repo-bootstrap/scraped"
# Virtual path prefix used when merging into the ingest dict (kept distinct so
# generated docs can cite scraped provenance).
INGEST_PREFIX = ".repo-bootstrap/scraped"


def scraped_dir_for_repo(repo_path: str | Path) -> Path:
    return Path(repo_path).resolve() / SCRAPED_SUBDIR


def persist_artifacts(repo_path: str | Path, result: ScrapeResult) -> list[Path]:
    """Write each scraped artifact to disk as a Markdown file. Returns paths."""
    out_dir = scraped_dir_for_repo(repo_path)
    out_dir.mkdir(parents=True, exist_ok=True)

    written: list[Path] = []
    seen: dict[str, int] = {}
    for artifact in result.artifacts:
        base = artifact.name or "page"
        # Disambiguate duplicate slugs.
        seen[base] = seen.get(base, 0) + 1
        fname = base if seen[base] == 1 else f"{base}-{seen[base]}"
        path = out_dir / f"{fname}.md"
        path.write_text(_artifact_to_markdown(artifact), encoding="utf-8")
        written.append(path)
    return written


def _artifact_to_markdown(artifact: ScrapedArtifact) -> str:
    title = artifact.metadata.get("title", artifact.name)
    return (
        f"# {title}\n\n"
        f"> Source: {artifact.source_url}\n"
        f"> Layout: {artifact.metadata.get('layout', 'unknown')} | kind: {artifact.kind}\n\n"
        f"{artifact.content}\n"
    )


def merge_into_ingest(
    ingested_files: dict[str, str],
    result: ScrapeResult,
) -> dict[str, str]:
    """Return a new dict with scraped *doc* artifacts added as virtual files.

    Only ``kind == "doc"`` artifacts are merged into the LLM input. ``access``
    artifacts are routed to ``access_context_summary`` instead, so credential
    pages don't pollute the setup-doc generation prompt.
    """
    merged = dict(ingested_files)
    for artifact in result.artifacts:
        if artifact.kind != "doc":
            continue
        key = f"{INGEST_PREFIX}/{artifact.name}.md"
        merged[key] = _artifact_to_markdown(artifact)
    return merged


def access_context_summary(result: ScrapeResult) -> list[dict[str, str]]:
    """Summarise access/credential pages the scraper reached.

    Returns a list of ``{"title", "url"}`` dicts describing *where* a human can
    obtain credentials. Never contains secret values.
    """
    summary: list[dict[str, str]] = []
    for artifact in result.artifacts:
        if artifact.kind != "access":
            continue
        summary.append(
            {
                "title": artifact.metadata.get("title", artifact.name),
                "url": artifact.source_url,
            }
        )
    return summary


def default_scrape_targets(
    repo_hints: Optional[dict] = None,
    extra: Optional[list[str]] = None,
) -> list[str]:
    """Best-effort list of URLs worth scraping for an IBM setup workflow.

    Starts from the IBM Cloud console (the common access/credential entry point)
    and appends any URLs the caller passes. Repo hints may later contribute
    internal doc URLs discovered during ingest.
    """
    targets = ["https://cloud.ibm.com"]
    if repo_hints:
        for url in repo_hints.get("internal_doc_urls", []) or []:
            if url not in targets:
                targets.append(url)
    if extra:
        for url in extra:
            if url not in targets:
                targets.append(url)
    return targets
