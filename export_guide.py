"""Export SetupDocument to intern-friendly HTML and downloadable PDF."""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from pathlib import Path

from models import SetupDocument, SetupStep, StepCategory

_CATEGORY_META = {
    StepCategory.SAFE_AUTOMATE: {
        "label": "Safe — runs automatically",
        "short": "Auto",
        "css": "badge-safe",
        "plain": "This step is safe to run on its own. Copy the command, paste it in your terminal, and press Enter.",
    },
    StepCategory.NEEDS_CONFIRMATION: {
        "label": "Ask first — may change your machine",
        "short": "Confirm",
        "css": "badge-confirm",
        "plain": "Read what this step does before running it. It might install software globally or overwrite a config file.",
    },
    StepCategory.REQUIRES_CREDENTIAL: {
        "label": "Needs a secret — ask your team",
        "short": "Secret",
        "css": "badge-secret",
        "plain": "You need a password, API key, or token. Never paste secrets into chat or commit them to git.",
    },
}


def _repo_display_name(repo_path: str) -> str:
    name = Path(repo_path).name
    return name.replace("-", " ").replace("_", " ").title()


def _infer_project_blurb(document: SetupDocument) -> str:
    hints = document.metadata.get("repo_hints") or {}
    if hints.get("python_import_module"):
        return (
            f"This is a Python project. After setup you will run services locally "
            f"and work with the `{hints['python_import_module']}` package."
        )
    return "Follow the steps below in order to get this repository running on your laptop."


def _prerequisites(document: SetupDocument) -> list[str]:
    items = [
        "A terminal (Terminal.app, iTerm, or VS Code integrated terminal)",
        "Git installed",
        "Internet access to download dependencies",
    ]
    hints = document.metadata.get("repo_hints") or {}
    if hints.get("dev_port"):
        items.append(f"A free local port (this project uses port {hints['dev_port']})")
    for step in document.steps:
        if "Python 3.11" in step.title or "3.11" in step.description:
            items.insert(0, "Python 3.11 or newer")
            break
    if any("docker" in (s.command or "").lower() for s in document.steps):
        items.append("Docker Desktop (only for optional Docker steps)")
    return items


def _quick_checklist(steps: list[SetupStep]) -> list[tuple[int, str, str]]:
    rows = []
    for step in steps:
        if step.title.startswith("(Optional)"):
            continue
        meta = _CATEGORY_META[step.category]
        rows.append((step.step_number, step.title, meta["short"]))
    return rows


def _render_step(step: SetupStep) -> str:
    meta = _CATEGORY_META[step.category]
    parts = [
        f'<article class="step-card">',
        f'  <div class="step-header">',
        f'    <span class="step-num">Step {step.step_number}</span>',
        f'    <span class="badge {meta["css"]}">{html.escape(meta["label"])}</span>',
        f"  </div>",
        f"  <h3>{html.escape(step.title)}</h3>",
        f'  <p class="plain-tip">{html.escape(meta["plain"])}</p>',
        f"  <p>{html.escape(step.description)}</p>",
    ]
    if step.command:
        parts.extend([
            '  <div class="command-block">',
            '    <div class="command-label">Run this in your terminal</div>',
            f"    <pre><code>{html.escape(step.command)}</code></pre>",
            "  </div>",
        ])
    if step.credential_name:
        parts.append(f'  <div class="credential-box">')
        parts.append(f'    <strong>What you need:</strong> <code>{html.escape(step.credential_name)}</code>')
        if step.credential_instructions:
            parts.append(f"    <p>{html.escape(step.credential_instructions)}</p>")
        parts.append("  </div>")
    parts.append("</article>")
    return "\n".join(parts)


def document_to_html(document: SetupDocument) -> str:
    """Render a polished, intern-friendly HTML setup guide."""
    repo_name = _repo_display_name(document.repo_path)
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    meta = document.metadata
    steps_html = "\n".join(_render_step(s) for s in document.steps)
    prereqs = "".join(f"<li>{html.escape(p)}</li>" for p in _prerequisites(document))
    checklist = "".join(
        f'<li><span class="chk-num">{n}</span> {html.escape(title)} '
        f'<span class="chk-tag">{html.escape(tag)}</span></li>'
        for n, title, tag in _quick_checklist(document.steps)
    )
    optional_count = sum(1 for s in document.steps if s.title.startswith("(Optional)"))
    required_count = len(document.steps) - optional_count

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>Setup Guide — {html.escape(repo_name)}</title>
  <style>
    @page {{ size: A4; margin: 18mm; }}
    * {{ box-sizing: border-box; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      line-height: 1.55; color: #1a1a2e; max-width: 820px; margin: 0 auto; padding: 32px 24px 64px;
      background: #f8f9fc;
    }}
    .cover {{
      background: linear-gradient(135deg, #0f62fe 0%, #001d6c 100%);
      color: white; padding: 40px 36px; border-radius: 12px; margin-bottom: 32px;
    }}
    .cover h1 {{ margin: 0 0 8px; font-size: 2rem; }}
    .cover .subtitle {{ opacity: 0.9; font-size: 1.1rem; margin-bottom: 20px; }}
    .cover .meta {{ font-size: 0.85rem; opacity: 0.75; }}
    .section {{
      background: white; border-radius: 10px; padding: 24px 28px; margin-bottom: 24px;
      box-shadow: 0 1px 4px rgba(0,0,0,0.06);
    }}
    h2 {{ color: #0f62fe; margin-top: 0; font-size: 1.25rem; border-bottom: 2px solid #edf1f7; padding-bottom: 8px; }}
    .blurb {{ font-size: 1.05rem; color: #393939; }}
    ul {{ padding-left: 1.2rem; }}
    li {{ margin-bottom: 6px; }}
    .checklist {{ list-style: none; padding: 0; }}
    .checklist li {{ padding: 10px 12px; background: #f4f7fb; border-radius: 6px; margin-bottom: 8px; }}
    .chk-num {{
      display: inline-block; background: #0f62fe; color: white; width: 24px; height: 24px;
      text-align: center; border-radius: 50%; font-size: 0.8rem; line-height: 24px; margin-right: 8px;
    }}
    .chk-tag {{ float: right; font-size: 0.75rem; background: #e0e0e0; padding: 2px 8px; border-radius: 4px; }}
    .legend {{ display: flex; flex-wrap: wrap; gap: 12px; }}
    .legend-item {{ flex: 1; min-width: 200px; padding: 12px; border-radius: 8px; font-size: 0.9rem; }}
    .legend-safe {{ background: #defbe6; }}
    .legend-confirm {{ background: #fff8e1; }}
    .legend-secret {{ background: #fce4ec; }}
    .step-card {{
      border: 1px solid #e8eaf0; border-radius: 10px; padding: 20px 24px; margin-bottom: 20px;
      page-break-inside: avoid;
    }}
    .step-header {{ display: flex; align-items: center; gap: 12px; margin-bottom: 8px; }}
    .step-num {{ font-weight: 700; color: #0f62fe; }}
    .badge {{ font-size: 0.72rem; padding: 4px 10px; border-radius: 999px; font-weight: 600; }}
    .badge-safe {{ background: #a7f0ba; color: #044317; }}
    .badge-confirm {{ background: #ffe066; color: #684e00; }}
    .badge-secret {{ background: #ffafd2; color: #510020; }}
    .plain-tip {{ background: #edf5ff; padding: 10px 14px; border-radius: 6px; font-size: 0.92rem; margin: 12px 0; }}
    .command-block {{ margin-top: 14px; }}
    .command-label {{ font-size: 0.8rem; color: #525252; margin-bottom: 4px; font-weight: 600; }}
    pre {{
      background: #161616; color: #f4f4f4; padding: 14px 16px; border-radius: 8px;
      overflow-x: auto; font-size: 0.88rem; margin: 0;
    }}
    code {{ font-family: "SF Mono", Monaco, "Courier New", monospace; }}
    .credential-box {{
      margin-top: 14px; padding: 14px 16px; background: #fff0f6; border-left: 4px solid #ee5396;
      border-radius: 0 8px 8px 0;
    }}
    .verify-list li {{ list-style: square; }}
    .footer {{ text-align: center; color: #6f6f6f; font-size: 0.8rem; margin-top: 40px; }}
    @media print {{
      body {{ background: white; padding: 0; }}
      .section, .cover {{ box-shadow: none; }}
    }}
  </style>
</head>
<body>
  <div class="cover">
    <h1>Setup Guide</h1>
    <div class="subtitle">{html.escape(repo_name)}</div>
    <div class="meta">
      Generated by repo-bootstrap &middot; {html.escape(generated)}<br/>
      Repository: {html.escape(document.repo_path)}<br/>
      {required_count} required steps &middot; {optional_count} optional &middot;
      {meta.get('ingested_file_count', '?')} repo files analyzed
    </div>
  </div>

  <div class="section">
    <h2>Read this first</h2>
    <p class="blurb">{html.escape(_infer_project_blurb(document))}</p>
    <p>This document was auto-generated from the repository's README, Makefile, CI config, and environment files.
    Work through the steps <strong>in order</strong>. If something fails, ask a teammate before skipping ahead.</p>
  </div>

  <div class="section">
    <h2>Before you start — prerequisites</h2>
    <ul>{prereqs}</ul>
  </div>

  <div class="section">
    <h2>Quick checklist (required steps only)</h2>
    <ul class="checklist">{checklist}</ul>
  </div>

  <div class="section">
    <h2>What the colored labels mean</h2>
    <div class="legend">
      <div class="legend-item legend-safe"><strong>Safe — runs automatically</strong><br/>Installs or creates files. Low risk.</div>
      <div class="legend-item legend-confirm"><strong>Ask first</strong><br/>May overwrite config or install globally.</div>
      <div class="legend-item legend-secret"><strong>Needs a secret</strong><br/>API key, password, or team credential required.</div>
    </div>
  </div>

  <div class="section">
    <h2>Detailed setup steps</h2>
    {steps_html}
  </div>

  <div class="section">
    <h2>How to know you're done</h2>
    <ul class="verify-list">
      <li>The dev server starts without errors</li>
      <li>You can open the admin UI in your browser</li>
      <li>Health check returns OK (if documented in the repo)</li>
      <li>You can log in with the credentials you configured in <code>.env</code></li>
    </ul>
  </div>

  <div class="footer">
    Generated by <strong>repo-bootstrap</strong> — IBM Integration track hackathon<br/>
    Save as PDF: open this file in a browser → File → Print → Save as PDF
  </div>
</body>
</html>"""


def save_setup_html(document: SetupDocument, output_path: str) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document_to_html(document), encoding="utf-8")


def save_setup_pdf(document: SetupDocument, output_path: str) -> None:
    """Write PDF guide; falls back to HTML-only if PDF engine unavailable."""
    html_content = document_to_html(document)
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    try:
        from xhtml2pdf import pisa
    except ImportError:
        raise ImportError(
            "PDF export requires xhtml2pdf. Install with: pip install xhtml2pdf"
        ) from None

    with open(path, "wb") as pdf_file:
        result = pisa.CreatePDF(html_content, dest=pdf_file, encoding="utf-8")

    if result.err:
        raise RuntimeError(f"PDF generation failed with {result.err} error(s)")


def default_guide_paths(repo_path: str) -> tuple[Path, Path]:
    base = Path(repo_path) / ".repo-bootstrap"
    return base / "setup-guide.html", base / "setup-guide.pdf"


def export_setup_guide(document: SetupDocument, repo_path: str) -> tuple[str, str]:
    """Export HTML and PDF guides; returns (html_path, pdf_path)."""
    html_path, pdf_path = default_guide_paths(repo_path)
    save_setup_html(document, str(html_path))
    save_setup_pdf(document, str(pdf_path))
    return str(html_path), str(pdf_path)
