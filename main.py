"""CLI entry point for repo-bootstrap — orchestrates Stages 0–3."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Confirm, Prompt

import generate_doc
import ingest
import executor
import verify
from export_markdown import save_setup_markdown
from export_guide import export_setup_guide, save_setup_html, save_setup_pdf, default_guide_paths
from models import SetupDocument, StepCategory, StepResult, VerificationResult
from repo_hints import extract_repo_hints, refine_steps_with_hints
from workflow import should_use_cached_doc, workflow_output_paths
import scrape_integration

console = Console()


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="repo-bootstrap",
        description="Automated repository setup: ingest → generate → execute → verify.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    setup_parser = subparsers.add_parser(
        "setup",
        help="Run full setup pipeline on a local repository.",
    )
    setup_parser.add_argument(
        "repo_path",
        type=str,
        help="Path to the local repository to bootstrap.",
    )
    setup_parser.add_argument(
        "--demo-mode",
        action="store_true",
        help=(
            "Inject a fake requires_credential step (IBM_INTERNAL_TOKEN) for live demos "
            "without touching real secrets."
        ),
    )
    setup_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned actions without executing commands (Stage 2).",
    )
    setup_parser.add_argument(
        "--generate-only",
        action="store_true",
        help="Run Stages 0–1 only (ingest + generate document); skip execute and verify.",
    )
    setup_parser.add_argument(
        "--use-cached-doc",
        action="store_true",
        help="Skip Stage 1 and load setup document from --output or .repo-bootstrap/setup-doc.json.",
    )
    setup_parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Non-interactive: auto-confirm steps and generate local dev credentials.",
    )
    setup_parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip steps already marked complete in .repo-bootstrap/execution-state.json.",
    )
    setup_parser.add_argument(
        "--markdown",
        action="store_true",
        help="Export Markdown SETUP.md (developer-oriented).",
    )
    setup_parser.add_argument(
        "--guide",
        action="store_true",
        help="Export intern-friendly HTML + PDF setup guide (setup-guide.html / setup-guide.pdf).",
    )
    setup_parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Save generated setup document JSON to this path (default: <repo>/.repo-bootstrap/setup-doc.json).",
    )

    workflow_parser = subparsers.add_parser(
        "workflow",
        help="Full automated pipeline: scrape → plan → execute instructions → verify → export PDF.",
    )
    workflow_parser.add_argument(
        "repo_path",
        type=str,
        help="Path to the local repository to bootstrap.",
    )
    workflow_parser.add_argument(
        "--demo-mode",
        action="store_true",
        help="Inject fake IBM_INTERNAL_TOKEN step for credential demo.",
    )
    workflow_parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Auto-confirm safe/risky steps; auto-fill dev credentials; auto-probe local URLs.",
    )
    workflow_parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip steps already completed in execution-state.json.",
    )
    workflow_parser.add_argument(
        "--regenerate",
        action="store_true",
        help="Force new LLM setup plan even if setup-doc.json exists.",
    )
    workflow_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate guide and show execution plan without running commands.",
    )
    workflow_parser.add_argument(
        "--scrape",
        action="store_true",
        help=(
            "Enable the Selenium browser layer: reuse a persistent IBM Cloud/SSO "
            "session, pause for human login at blockers, and feed scraped docs "
            "into the setup plan. Requires `pip install selenium` + Chrome."
        ),
    )
    workflow_parser.add_argument(
        "--scrape-url",
        action="append",
        default=None,
        metavar="URL",
        help="Additional URL for the scraper to visit (repeatable).",
    )
    workflow_parser.add_argument(
        "--scrape-headless",
        action="store_true",
        help="Run the scraper browser headless (not recommended — blockers need a visible window).",
    )

    guide_parser = subparsers.add_parser(
        "guide",
        help="Conversational guided setup for the current repo (reads files, explains "
             "requirements, writes a guide, then optionally runs it step by step).",
    )
    guide_parser.add_argument(
        "repo_path",
        type=str,
        nargs="?",
        default=".",
        help="Path to the repository to set up (default: current directory).",
    )
    mode_group = guide_parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--auto",
        dest="mode",
        action="store_const",
        const="auto",
        help="Skip the prompt and run the setup guide autonomously.",
    )
    mode_group.add_argument(
        "--manual",
        dest="mode",
        action="store_const",
        const="manual",
        help="Skip the prompt and just produce the guide for you to follow yourself.",
    )
    guide_parser.set_defaults(mode=None)

    return parser


def _rich_handoff_callback(message: str, url: str) -> None:
    """Rich-styled blocker handoff prompt for the scraper."""
    console.print(Panel(
        f"{message}\n\n[bold]Current page:[/bold] {url}\n\n"
        "Sign in / clear the wall in the [bold]open Chrome window[/bold]. "
        "The scraper resumes automatically once it detects the wall is gone "
        "(or press Enter here once you're through).",
        title="[magenta]Blocker — human login required[/magenta]",
        border_style="magenta",
    ))
    try:
        input()
    except EOFError:
        pass


def _run_scrape_phase(
    repo_path: Path,
    ingested_files: dict[str, str],
    repo_hints: dict,
    *,
    scrape_urls: list[str] | None,
    headless: bool,
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Run the Selenium scraper and merge results into the ingest set.

    Degrades gracefully: if Selenium/Chrome is unavailable, prints a warning and
    returns the inputs unchanged so the pipeline still runs.
    """
    import browser_session
    import scraper

    console.rule("[bold]Scrape[/bold] Browser layer (Selenium)")

    if not browser_session.selenium_available():
        console.print(
            "[yellow]Selenium not installed — skipping --scrape.[/yellow] "
            "Run [cyan]pip install selenium[/cyan] (+ Chrome) to enable it."
        )
        return ingested_files, []

    targets = scrape_integration.default_scrape_targets(repo_hints, extra=scrape_urls)
    console.print(f"Visiting [green]{len(targets)}[/green] target(s) with a persistent session.")

    try:
        with browser_session.browser_session(str(repo_path), headless=headless) as driver:
            session = scraper.ScraperSession(driver, on_handoff=_rich_handoff_callback)
            result = session.run(targets)
    except browser_session.BrowserUnavailableError as exc:
        console.print(f"[yellow]Browser unavailable — skipping --scrape:[/yellow] {exc}")
        return ingested_files, []

    written = scrape_integration.persist_artifacts(str(repo_path), result)
    merged = scrape_integration.merge_into_ingest(ingested_files, result)
    access_summary = scrape_integration.access_context_summary(result)

    console.print(
        f"Captured [green]{len(result.artifacts)}[/green] page(s), "
        f"[yellow]{result.blockers_encountered}[/yellow] blocker handoff(s); "
        f"saved {len(written)} doc(s) to .repo-bootstrap/scraped/."
    )
    if access_summary:
        console.print(f"Recorded [magenta]{len(access_summary)}[/magenta] credential-source page(s).")
    return merged, access_summary


def run_setup(
    repo_path: str,
    *,
    demo_mode: bool = False,
    dry_run: bool = False,
    generate_only: bool = False,
    use_cached_doc: bool = False,
    auto_yes: bool = False,
    resume: bool = False,
    export_markdown: bool = False,
    export_guide: bool = False,
    output: str | None = None,
    scrape: bool = False,
    scrape_urls: list[str] | None = None,
    scrape_headless: bool = False,
) -> int:
    """Orchestrate Stages 0 → 1 → 2 → 3 for the given repository."""
    resolved = Path(repo_path).resolve()

    console.print(Panel.fit(
        f"[bold]repo-bootstrap[/bold]\nTarget: [cyan]{resolved}[/cyan]",
        border_style="blue",
    ))

    # --- Stage 0: Ingest ---
    console.rule("[bold]Stage 0[/bold] Ingest")
    try:
        ingested_files = ingest.ingest_repo(resolved)
    except FileNotFoundError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        return 1

    candidates = sorted(ingested_files.keys())
    console.print(f"Ingested [green]{len(candidates)}[/green] setup-relevant file(s).")
    _print_ingest_table(candidates)

    if not ingested_files:
        console.print("[red]No setup files found — cannot continue.[/red]")
        return 1

    repo_hints = extract_repo_hints(str(resolved), ingested_files)

    # --- Optional scrape phase (Selenium browser layer) ---
    scraped_access_context: list[dict[str, str]] = []
    if scrape:
        ingested_files, scraped_access_context = _run_scrape_phase(
            resolved,
            ingested_files,
            repo_hints,
            scrape_urls=scrape_urls,
            headless=scrape_headless,
        )

    # --- Stage 1: Generate setup document ---
    console.rule("[bold]Stage 1[/bold] Generate setup document")
    document: SetupDocument | None = None

    if use_cached_doc:
        doc_path = Path(output) if output else resolved / ".repo-bootstrap" / "setup-doc.json"
        try:
            document = _load_document(doc_path, str(resolved))
            console.print(f"Loaded cached setup document from [cyan]{doc_path}[/cyan]")
            document.steps = refine_steps_with_hints(document.steps, repo_hints)
            document.metadata["repo_hints"] = repo_hints
        except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
            console.print(f"[red]Could not load cached document:[/red] {exc}")
            return 1
    else:
        try:
            document = generate_doc.generate_setup_document(str(resolved), ingested_files)
        except EnvironmentError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            return 1
        except Exception as exc:
            console.print(f"[red]Document generation failed:[/red] {exc}")
            return 1

        if demo_mode:
            document = generate_doc.inject_demo_credential_step(document)
            console.print("[yellow]Demo mode:[/yellow] injected IBM_INTERNAL_TOKEN step.")

        _save_document(document, resolved, output)

    if scraped_access_context:
        document.metadata["scraped_access_context"] = scraped_access_context

    _export_markdown_if_requested(document, resolved, output, export_markdown)
    _export_guide_if_requested(document, resolved, export_guide)

    _print_setup_plan(document)

    if generate_only:
        console.print("\n[bold green]Generate-only complete.[/bold green] Skipped execute and verify.")
        return 0

    # --- Stage 2: Execute ---
    console.rule("[bold]Stage 2[/bold] Execute")
    if dry_run:
        console.print("[dim]Dry run — commands will be shown but not executed.[/dim]")

    if auto_yes:
        console.print("[yellow]Auto-yes mode:[/yellow] confirming steps and generating local credentials.")

    if resume:
        console.print("[cyan]Resume mode:[/cyan] skipping previously completed steps.")

    step_results = executor.execute_steps(
        document.steps,
        repo_path=str(resolved),
        on_confirm=None if auto_yes else _rich_confirm_callback,
        on_credential=None if auto_yes else _rich_credential_callback,
        dry_run=dry_run,
        auto_yes=auto_yes,
        resume=resume,
        repo_hints=repo_hints,
    )
    _print_execution_results(step_results)

    # --- Stage 3: Verify ---
    console.rule("[bold]Stage 3[/bold] Verify")
    verification_results = verify.verify_setup(
        str(resolved),
        ingested_files=ingested_files,
        execution_context={"ingested_files": ingested_files, "repo_hints": repo_hints},
    )
    _print_verification_results(verification_results)

    exit_code = _compute_exit_code(step_results, verification_results)
    if exit_code == 0:
        console.print("\n[bold green]Pipeline completed successfully.[/bold green]")
    else:
        console.print("\n[bold yellow]Pipeline finished with failures — review results above.[/bold yellow]")
    return exit_code


def run_workflow(
    repo_path: str,
    *,
    demo_mode: bool = False,
    auto_yes: bool = False,
    resume: bool = False,
    regenerate: bool = False,
    dry_run: bool = False,
    scrape: bool = False,
    scrape_urls: list[str] | None = None,
    scrape_headless: bool = False,
) -> int:
    """One-command automated workflow: plan → execute instructions → verify → export guide."""
    resolved = Path(repo_path).resolve()
    use_cached = should_use_cached_doc(resolved, regenerate=regenerate)

    console.print(Panel.fit(
        "[bold]repo-bootstrap workflow[/bold]\n"
        f"Automated instruction runner\nTarget: [cyan]{resolved}[/cyan]",
        border_style="green",
    ))

    if use_cached:
        console.print("[dim]Using existing setup-doc.json (pass --regenerate to call Claude again)[/dim]")
    else:
        console.print("[dim]Will generate a fresh setup plan via Claude[/dim]")

    exit_code = run_setup(
        str(resolved),
        demo_mode=demo_mode,
        dry_run=dry_run,
        generate_only=False,
        use_cached_doc=use_cached,
        auto_yes=auto_yes,
        resume=resume,
        export_markdown=False,
        export_guide=True,
        output=None,
        scrape=scrape,
        scrape_urls=scrape_urls,
        scrape_headless=scrape_headless,
    )

    # Always surface the generated artifacts — the setup guide/PDF is the whole
    # deliverable and is useful even when some optional steps failed (e.g. Docker
    # not installed). Previously this was hidden on any non-zero exit.
    _print_workflow_outputs(resolved)
    if exit_code != 0 and not dry_run:
        console.print(
            "\n[dim]Note: some steps failed (often optional/environment — e.g. Docker "
            "not running). The setup guide above was still generated.[/dim]"
        )
    return exit_code


def _print_workflow_outputs(repo_path: Path) -> None:
    paths = workflow_output_paths(repo_path)
    console.rule("[bold]Workflow outputs[/bold]")
    table = Table(show_header=True)
    table.add_column("Artifact")
    table.add_column("Path", overflow="fold")
    table.add_row("Setup plan (JSON)", str(paths["json"]))
    table.add_row("Intern guide (PDF)", str(paths["pdf"]))
    table.add_row("Intern guide (HTML)", str(paths["html"]))
    table.add_row("Execution checkpoint", str(paths["state"]))
    console.print(table)
    console.print(
        "\n[bold]Automated:[/bold] safe commands run automatically. "
        "[bold]Paused:[/bold] credentials & destructive steps need you (unless --yes)."
    )


def _load_document(path: Path, repo_path: str) -> SetupDocument:
    if not path.is_file():
        raise FileNotFoundError(f"No cached setup document at {path}")

    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)

    steps = generate_doc.parse_steps_from_json(json.dumps(data.get("steps", [])))
    return SetupDocument(
        repo_path=repo_path,
        steps=steps,
        metadata=data.get("metadata", {}),
    )


def _save_document(document: SetupDocument, repo_path: Path, output: str | None) -> None:
    out = Path(output) if output else repo_path / ".repo-bootstrap" / "setup-doc.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    generate_doc.save_setup_document(document, str(out))
    console.print(f"Saved setup document → [cyan]{out}[/cyan]")


def _export_guide_if_requested(document: SetupDocument, repo_path: Path, export_guide: bool) -> None:
    if not export_guide:
        return
    try:
        html_path, pdf_path = export_setup_guide(document, str(repo_path))
        console.print(f"Saved intern guide (HTML) → [cyan]{html_path}[/cyan]")
        console.print(f"Saved intern guide (PDF)  → [cyan]{pdf_path}[/cyan]")
    except ImportError as exc:
        console.print(f"[yellow]PDF skipped:[/yellow] {exc}")
        html_path, _ = default_guide_paths(str(repo_path))
        save_setup_html(document, str(html_path))
        console.print(f"Saved intern guide (HTML) → [cyan]{html_path}[/cyan]")
    except Exception as exc:
        console.print(f"[red]Guide export failed:[/red] {exc}")
        html_path, _ = default_guide_paths(str(repo_path))
        save_setup_html(document, str(html_path))
        console.print(f"Saved HTML fallback → [cyan]{html_path}[/cyan]")


def _export_markdown_if_requested(
    document: SetupDocument,
    repo_path: Path,
    output: str | None,
    export_markdown: bool,
) -> None:
    if not export_markdown:
        return
    if output:
        md_path = Path(output).with_suffix(".md")
    else:
        md_path = repo_path / ".repo-bootstrap" / "SETUP.md"
    save_setup_markdown(document, str(md_path))
    console.print(f"Saved Markdown guide → [cyan]{md_path}[/cyan]")


def _print_ingest_table(files: list[str]) -> None:
    table = Table(title="Ingested Files", show_lines=False)
    table.add_column("File", style="cyan")
    for path in files[:20]:
        table.add_row(path)
    if len(files) > 20:
        table.add_row(f"... and {len(files) - 20} more")
    console.print(table)


def _category_style(category: StepCategory) -> str:
    return {
        StepCategory.SAFE_AUTOMATE: "green",
        StepCategory.NEEDS_CONFIRMATION: "yellow",
        StepCategory.REQUIRES_CREDENTIAL: "magenta",
    }.get(category, "white")


def _print_setup_plan(document: SetupDocument) -> None:
    table = Table(title=f"Setup Plan ({len(document.steps)} steps)")
    table.add_column("#", style="dim", width=4)
    table.add_column("Title")
    table.add_column("Category")
    table.add_column("Command", overflow="fold", max_width=40)

    for step in document.steps:
        table.add_row(
            str(step.step_number),
            step.title,
            f"[{_category_style(step.category)}]{step.category.value}[/]",
            step.command or "—",
        )
    console.print(table)


def _print_execution_results(results: list[StepResult]) -> None:
    table = Table(title="Execution Results")
    table.add_column("#", style="dim", width=4)
    table.add_column("Title")
    table.add_column("Status")
    table.add_column("Notes", overflow="fold", max_width=50)

    for r in results:
        status_style = {
            "success": "green",
            "failed": "red",
            "skipped": "yellow",
        }.get(r.status, "white")
        note = r.error or (r.output[:120] + "..." if r.output and len(r.output) > 120 else r.output) or "—"
        table.add_row(str(r.step_number), r.title, f"[{status_style}]{r.status}[/]", note)

    console.print(table)


def _print_verification_results(results: list[VerificationResult]) -> None:
    table = Table(title="Verification Results")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Notes", overflow="fold", max_width=50)

    for r in results:
        style = {"pass": "green", "fail": "red", "skipped": "yellow"}.get(r.status, "white")
        note = r.error or (r.output[:120] + "..." if r.output and len(r.output) > 120 else r.output) or "—"
        table.add_row(r.name, f"[{style}]{r.status}[/]", note)

    console.print(table)


def _rich_confirm_callback(step) -> bool:
    console.print(Panel(
        f"{step.description}\n\n[bold]Command:[/bold] {step.command or '(none)'}",
        title=f"[yellow]Confirmation required[/yellow] — Step {step.step_number}: {step.title}",
        border_style="yellow",
    ))
    return Confirm.ask("Run this step?", default=False)


def _rich_credential_callback(step):
    console.print(Panel(
        step.credential_instructions or step.description,
        title=f"[magenta]Credential required[/magenta] — {step.credential_name}",
        border_style="magenta",
    ))
    value = Prompt.ask(
        f"Enter value for {step.credential_name} (hidden, Enter to skip)",
        password=True,
        default="",
    )
    return value if value else None


def _compute_exit_code(
    step_results: list[StepResult],
    verification_results: list[VerificationResult],
) -> int:
    if any(r.status == "failed" for r in step_results):
        return 1
    if any(r.status == "fail" for r in verification_results):
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI main entry point."""
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "setup":
        return run_setup(
            args.repo_path,
            demo_mode=args.demo_mode,
            dry_run=args.dry_run,
            generate_only=args.generate_only,
            use_cached_doc=args.use_cached_doc,
            auto_yes=args.yes,
            resume=args.resume,
            export_markdown=args.markdown,
            export_guide=args.guide,
            output=args.output,
        )

    if args.command == "workflow":
        return run_workflow(
            args.repo_path,
            demo_mode=args.demo_mode,
            auto_yes=args.yes,
            resume=args.resume,
            regenerate=args.regenerate,
            dry_run=args.dry_run,
            scrape=args.scrape,
            scrape_urls=args.scrape_url,
            scrape_headless=args.scrape_headless,
        )

    if args.command == "guide":
        import guided
        return guided.run_guided(args.repo_path, mode=args.mode)

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
