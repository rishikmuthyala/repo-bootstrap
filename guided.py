"""Interactive, conversational guided setup (the `guide` command).

Flow:
  1. Greet + analyse the current repo, narrating what it is, which files matter,
     and the aggregated setup requirements.
  2. Generate a step-by-step setup plan (Claude if available, else a local
     heuristic analyzer — works with no API credits).
  3. Save a readable setup guide (HTML/PDF/Markdown) the user can follow manually.
  4. Ask: read it yourself (manual) or let the agent follow it (autonomous)?
  5. Autonomous: walk each step.
       - safe_automate     -> run automatically, verify, retry-on-failure.
       - needs_confirmation -> show the command, pause for y/n, run, verify.
       - requires_credential -> explain how/where to obtain it, pause for masked
         input, then continue.
     After each step it checks the result; if a step fails it offers to let the
     user fix it and retries.
  6. End with a clear success message.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

import executor
import generate_doc
import ingest
import verify
import heuristic_plan
from export_guide import default_guide_paths, export_setup_guide, save_setup_html
from export_markdown import save_setup_markdown
from models import SetupDocument, SetupStep, StepCategory, StepResult

console = Console()

_CATEGORY_BADGE = {
    StepCategory.SAFE_AUTOMATE: "[green]safe · auto[/green]",
    StepCategory.NEEDS_CONFIRMATION: "[yellow]needs your OK[/yellow]",
    StepCategory.REQUIRES_CREDENTIAL: "[magenta]needs a credential[/magenta]",
}


# --------------------------------------------------------------------------- #
# Interactive callbacks
# --------------------------------------------------------------------------- #

def _confirm_callback(step: SetupStep) -> bool:
    console.print(Panel(
        f"{step.description}\n\n[bold]Command:[/bold] {step.command or '(manual step)'}",
        title=f"[yellow]Confirm step {step.step_number}: {step.title}[/yellow]",
        border_style="yellow",
    ))
    return Confirm.ask("Run this step?", default=True)


def _credential_callback(step: SetupStep) -> Optional[str]:
    console.print(Panel(
        f"[bold]Why:[/bold] {step.description}\n\n"
        f"[bold]How to get it:[/bold] {step.credential_instructions or 'See the repo docs.'}",
        title=f"[magenta]Credential needed: {step.credential_name}[/magenta]",
        border_style="magenta",
    ))
    console.print("[dim]Take your time — go get the value, then paste it below. Input is hidden and never logged.[/dim]")
    value = Prompt.ask(
        f"Paste {step.credential_name} (or press Enter to skip)",
        password=True,
        default="",
    )
    return value or None


# --------------------------------------------------------------------------- #
# Phase 1 — analysis narration
# --------------------------------------------------------------------------- #

def _narrate_analysis(analysis: dict) -> None:
    console.print(Panel.fit(
        f"[bold]Hi! Let's get [cyan]{analysis['repo_name']}[/cyan] running.[/bold]\n"
        "I'll read your repo, explain what it needs, write you a setup guide, "
        "and (if you want) walk through it with you step by step.",
        border_style="blue",
    ))

    console.print(f"\n[bold]Where we are:[/bold] {analysis['repo_path']}")
    console.print(f"[bold]Detected stack:[/bold] {', '.join(analysis['languages'])}")
    console.print(f"[bold]Scanned:[/bold] {analysis['file_count']} setup-relevant file(s)")

    if analysis["important_files"]:
        table = Table(title="Files that define your setup", show_header=False)
        table.add_column("File", style="cyan")
        for f in analysis["important_files"]:
            table.add_row(f)
        console.print(table)

    if analysis["requirements"]:
        console.print("\n[bold]To run this locally, you'll need:[/bold]")
        for req in analysis["requirements"]:
            console.print(f"  • {req}")

    if analysis["credentials"]:
        console.print(
            "\n[magenta]Heads up:[/magenta] this repo needs credentials — "
            f"{', '.join(analysis['credentials'])}. "
            "I'll only ask for each one at the exact step it's needed, and tell you where to get it."
        )


# --------------------------------------------------------------------------- #
# Phase 2 — plan generation (Claude -> heuristic fallback)
# --------------------------------------------------------------------------- #

def _generate_plan(
    repo_path: str,
    ingested_files: dict[str, str],
    analysis: dict,
) -> tuple[SetupDocument, str]:
    """Return (document, source_label). Falls back to the local analyzer."""
    try:
        document = generate_doc.generate_setup_document(repo_path, ingested_files)
        return document, "Claude (claude-sonnet-4-6)"
    except EnvironmentError:
        console.print("[dim]No Anthropic API key set — using the built-in local analyzer instead.[/dim]")
    except Exception as exc:  # noqa: BLE001 - billing, network, parse, etc.
        console.print(f"[dim]Anthropic API unavailable ({_short(exc)}) — using the built-in local analyzer.[/dim]")

    document = heuristic_plan.build_heuristic_document(repo_path, ingested_files, analysis=analysis)
    return document, "built-in local analyzer (no API)"


def _short(exc: Exception) -> str:
    text = str(exc)
    return text if len(text) <= 80 else text[:77] + "..."


# --------------------------------------------------------------------------- #
# Phase 3 — guide export
# --------------------------------------------------------------------------- #

def _export_guide(document: SetupDocument, repo_path: str) -> Optional[Path]:
    """Write HTML+PDF (and Markdown). Returns the PDF path if produced."""
    try:
        html_path, pdf_path = export_setup_guide(document, repo_path)
        console.print(f"Setup guide (PDF):  [cyan]{pdf_path}[/cyan]")
        console.print(f"Setup guide (HTML): [cyan]{html_path}[/cyan]")
        pdf_result: Optional[Path] = Path(pdf_path)
    except Exception as exc:  # noqa: BLE001 - PDF backend optional
        html_path, _ = default_guide_paths(repo_path)
        save_setup_html(document, str(html_path))
        console.print(f"Setup guide (HTML): [cyan]{html_path}[/cyan] [dim](PDF skipped: {_short(exc)})[/dim]")
        pdf_result = None
    try:
        md_path = Path(repo_path).resolve() / ".repo-bootstrap" / "SETUP.md"
        save_setup_markdown(document, str(md_path))
        console.print(f"Setup guide (Markdown): [cyan]{md_path}[/cyan]")
    except Exception:  # noqa: BLE001
        pass
    return pdf_result


def _print_plan(document: SetupDocument) -> None:
    table = Table(title=f"Your setup guide — {len(document.steps)} steps")
    table.add_column("#", style="dim", width=3)
    table.add_column("Step")
    table.add_column("Type")
    for step in document.steps:
        table.add_row(
            str(step.step_number),
            step.title,
            _CATEGORY_BADGE.get(step.category, str(step.category.value)),
        )
    console.print(table)


# --------------------------------------------------------------------------- #
# Phase 5 — autonomous step execution with verify + retry
# --------------------------------------------------------------------------- #

def _run_step(step: SetupStep, repo_path: str, hints: dict, idx: int, total: int) -> StepResult:
    console.rule(f"[bold]Step {idx}/{total}[/bold] · {step.title}  {_CATEGORY_BADGE.get(step.category, '')}")
    console.print(step.description)
    if step.command and step.category != StepCategory.REQUIRES_CREDENTIAL:
        console.print(f"[dim]$ {step.command}[/dim]")

    while True:
        result = executor.execute_single_step(
            step,
            repo_path=repo_path,
            on_confirm=_confirm_callback,
            on_credential=_credential_callback,
            repo_hints=hints,
        )

        if result.status == "success":
            detail = (result.output or "Done.").strip().splitlines()
            console.print(f"[green]✓ Done.[/green] {detail[0] if detail else ''}")
            return result

        if result.status == "skipped":
            console.print(f"[yellow]↷ Skipped:[/yellow] {(result.output or '').strip()}")
            return result

        # failed — double-check with the user and offer a retry.
        console.print(Panel(
            f"{(result.error or '')}\n{(result.output or '').strip()}".strip(),
            title=f"[red]Step {step.step_number} didn't succeed[/red]",
            border_style="red",
        ))
        if Confirm.ask("Want to fix the issue and have me try this step again?", default=True):
            console.print("[dim]Make the fix in another terminal/window, then press Enter to retry.[/dim]")
            Prompt.ask("Press Enter to retry", default="")
            continue
        console.print("[yellow]Okay, moving on — you can re-run this step later.[/yellow]")
        return result


def _autonomous(document: SetupDocument, repo_path: str, hints: dict) -> list[StepResult]:
    console.print(Panel.fit(
        "[bold]Autonomous mode.[/bold] I'll run the safe steps for you, pause for a yes/no "
        "on anything with side effects, and stop for your input whenever a credential is needed.",
        border_style="green",
    ))
    results: list[StepResult] = []
    total = len(document.steps)
    for idx, step in enumerate(document.steps, start=1):
        results.append(_run_step(step, repo_path, hints, idx, total))
    return results


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def run_guided(
    repo_path: str = ".",
    *,
    mode: Optional[str] = None,  # "manual" | "auto" | None (ask)
) -> int:
    """Run the conversational guided setup for a repo (defaults to current dir)."""
    resolved = Path(repo_path).resolve()
    if not resolved.is_dir():
        console.print(f"[red]Not a directory:[/red] {resolved}")
        return 1

    # Phase 0 — ingest
    try:
        ingested_files = ingest.ingest_repo(resolved)
    except FileNotFoundError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        return 1
    if not ingested_files:
        console.print("[red]No setup-relevant files found here — is this a code repository?[/red]")
        return 1

    # Phase 1 — analyse + narrate
    analysis = heuristic_plan.analyze_repo(str(resolved), ingested_files)
    _narrate_analysis(analysis)

    # Phase 2 — generate plan
    console.rule("[bold]Building your setup guide[/bold]")
    document, source = _generate_plan(str(resolved), ingested_files, analysis)
    console.print(f"[dim]Plan source: {source}[/dim]")
    hints = document.metadata.get("repo_hints") or analysis.get("repo_hints") or {}

    # Phase 3 — save + show the guide
    doc_path = resolved / ".repo-bootstrap" / "setup-doc.json"
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    generate_doc.save_setup_document(document, str(doc_path))
    pdf_path = _export_guide(document, str(resolved))
    _print_plan(document)

    # Phase 4 — manual or autonomous?
    if mode is None:
        console.print(
            "\nYou can [bold]read[/bold] the guide above (and the saved PDF) and do it yourself, "
            "or I can [bold]run[/bold] it with you step by step."
        )
        choice = Prompt.ask(
            "How would you like to proceed?",
            choices=["read", "run"],
            default="run",
        )
        mode = "manual" if choice == "read" else "auto"

    if mode == "manual":
        console.print(Panel.fit(
            "[bold]All yours.[/bold] Open the setup guide"
            + (f" ([cyan]{pdf_path}[/cyan])" if pdf_path else "")
            + " and follow the steps at your own pace.\n"
            "Run me again with `run` any time you'd like me to drive.",
            border_style="blue",
        ))
        return 0

    # Phase 5 — autonomous execution
    results = _autonomous(document, str(resolved), hints)

    # Phase 6 — final verification + success message
    console.rule("[bold]Final check[/bold]")
    verification = verify.verify_setup(
        str(resolved),
        ingested_files=ingested_files,
        execution_context={"ingested_files": ingested_files, "repo_hints": hints},
    )
    _print_verification(verification)

    hard_failures = [r for r in results if r.status == "failed"]
    verify_failures = [v for v in verification if v.status == "fail"]
    return _final_message(analysis, results, hard_failures, verify_failures)


def _print_verification(results) -> None:
    table = Table(title="Verification")
    table.add_column("Check")
    table.add_column("Status")
    for r in results:
        style = {"pass": "green", "fail": "red", "skipped": "yellow"}.get(r.status, "white")
        table.add_row(r.name, f"[{style}]{r.status}[/]")
    console.print(table)


def _final_message(analysis, results, hard_failures, verify_failures) -> int:
    done = sum(1 for r in results if r.status == "success")
    skipped = sum(1 for r in results if r.status == "skipped")
    name = analysis["repo_name"]

    if not hard_failures and not verify_failures:
        console.print(Panel.fit(
            f"[bold green]✓ You're all set![/bold green]\n\n"
            f"Everything {name} needs has been installed and configured "
            f"({done} steps done"
            + (f", {skipped} skipped as not-needed" if skipped else "")
            + ").\nYou can go ahead and start working in your repo.",
            border_style="green",
        ))
        return 0

    console.print(Panel.fit(
        f"[bold yellow]Almost there.[/bold yellow] {done} step(s) completed, but a few still "
        "need attention:\n"
        + "\n".join(f"  • {r.title}: {r.error or 'see notes above'}" for r in hard_failures)
        + "\n".join(f"  • verify: {v.name} failed" for v in verify_failures),
        border_style="yellow",
    ))
    return 1
