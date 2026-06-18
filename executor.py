"""Stage 2: Execute setup steps with category-aware human interaction."""

from __future__ import annotations

import getpass
import os
import re
import secrets
import subprocess
from pathlib import Path
from typing import Callable, Optional

from models import SetupStep, StepCategory, StepResult

import execution_state
from instruction_runner import automation_note, infer_automation_command

ConfirmCallback = Callable[[SetupStep], bool]
CredentialCallback = Callable[[SetupStep], Optional[str]]

DEFAULT_COMMAND_TIMEOUT: int = 600
LONG_COMMAND_TIMEOUT: int = 3600
DEV_SERVER_PROBE_TIMEOUT: int = 25


def run_command(
    command: str,
    cwd: str,
    *,
    env: Optional[dict[str, str]] = None,
    timeout: Optional[int] = None,
) -> tuple[int, str, str]:
    """Run a single shell command and return (returncode, stdout, stderr)."""
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)

    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=cwd,
            env=merged_env,
            capture_output=True,
            text=True,
            timeout=timeout or DEFAULT_COMMAND_TIMEOUT,
        )
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        return 124, stdout, f"{stderr}\nCommand timed out after {timeout or DEFAULT_COMMAND_TIMEOUT}s".strip()


def default_confirm_callback(step: SetupStep) -> bool:
    """Default interactive y/n prompt for needs_confirmation steps."""
    print(f"\n[CONFIRMATION REQUIRED] Step {step.step_number}: {step.title}")
    print(step.description)
    if step.command:
        print(f"Command: {step.command}")
    while True:
        answer = input("Run this step? [y/N]: ").strip().lower()
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no", ""):
            return False
        print("Please enter 'y' or 'n'.")


def default_credential_callback(step: SetupStep) -> Optional[str]:
    """Default masked credential input for requires_credential steps."""
    print(f"\n[CREDENTIAL REQUIRED] Step {step.step_number}: {step.title}")
    print(step.description)
    if step.credential_instructions:
        print(step.credential_instructions)
    prompt = f"Enter value for {step.credential_name} (input hidden, Enter to skip): "
    value = getpass.getpass(prompt)
    return value if value else None


def apply_credential_to_env(credential_name: str, value: str) -> None:
    """Set an environment variable for subsequent steps without logging the value."""
    os.environ[credential_name] = value


def update_env_file(repo_path: str, updates: dict[str, str]) -> None:
    """Update or append KEY=value lines in the repo's .env file."""
    env_path = Path(repo_path) / ".env"
    lines: list[str] = []
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        if not line.strip() or line.strip().startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in remaining:
            new_lines.append(f"{key}={remaining.pop(key)}")
        else:
            new_lines.append(line)

    for key, value in remaining.items():
        new_lines.append(f"{key}={value}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def apply_init_secrets_output(repo_path: str, output: str) -> None:
    """Parse init_secrets stdout and write JWT/AUTH keys into .env."""
    updates: dict[str, str] = {}
    for line in output.splitlines():
        match = re.match(r"^(JWT_SECRET_KEY|AUTH_ENCRYPTION_SECRET)=(.+)$", line.strip())
        if match:
            updates[match.group(1)] = match.group(2)
    if updates:
        update_env_file(repo_path, updates)


def auto_confirm_callback(step: SetupStep) -> bool:
    """Auto-approve confirmation steps (--yes mode)."""
    if "(Optional)" in step.title:
        return False
    return True


def auto_credential_callback(step: SetupStep) -> Optional[str]:
    """Generate local dev credentials for non-interactive runs (--yes mode)."""
    if "(Optional)" in step.title:
        return None

    name = step.credential_name or ""
    if name == "IBM_INTERNAL_TOKEN":
        return "demo-token-local"
    if name == "BASIC_AUTH_PASSWORD":
        return secrets.token_urlsafe(16)
    if name == "PLATFORM_ADMIN_PASSWORD":
        return secrets.token_urlsafe(24)
    if name in {"JWT_SECRET_KEY", "AUTH_ENCRYPTION_SECRET"}:
        return secrets.token_urlsafe(32)
    return secrets.token_urlsafe(24)


def _command_timeout(command: str) -> int:
    if any(token in command for token in ("install-dev", "make test", "pip install")):
        return LONG_COMMAND_TIMEOUT
    if "make dev" in command:
        return DEV_SERVER_PROBE_TIMEOUT
    return DEFAULT_COMMAND_TIMEOUT


def execute_steps(
    steps: list[SetupStep],
    *,
    repo_path: str,
    on_confirm: Optional[ConfirmCallback] = None,
    on_credential: Optional[CredentialCallback] = None,
    dry_run: bool = False,
    auto_yes: bool = False,
    resume: bool = False,
    repo_hints: Optional[dict] = None,
) -> list[StepResult]:
    """Walk setup steps in order, branching by category."""
    steps_to_run, prior_results = execution_state.filter_steps_for_resume(
        steps, repo_path, resume=resume,
    )
    if resume and prior_results:
        pass  # resume banner printed by main.py

    confirm = on_confirm or (auto_confirm_callback if auto_yes else default_confirm_callback)
    credential = on_credential or (auto_credential_callback if auto_yes else default_credential_callback)
    ordered = sorted(steps_to_run, key=lambda s: s.step_number)
    results: list[StepResult] = list(prior_results)
    completed_numbers = [r.step_number for r in prior_results]

    hints = repo_hints or {}

    for step in ordered:
        if step.category == StepCategory.SAFE_AUTOMATE:
            result = _execute_safe_step(step, repo_path, dry_run=dry_run, repo_hints=hints)
        elif step.category == StepCategory.NEEDS_CONFIRMATION:
            result = _execute_confirmation_step(
                step, repo_path, confirm, dry_run=dry_run, repo_hints=hints, auto_yes=auto_yes,
            )
        elif step.category == StepCategory.REQUIRES_CREDENTIAL:
            result = _execute_credential_step(step, repo_path, credential, dry_run=dry_run)
        else:
            result = StepResult(
                step_number=step.step_number,
                title=step.title,
                category=step.category,
                status="failed",
                error=f"Unknown category: {step.category}",
            )

        results.append(result)
        if not dry_run and result.status in {"success", "skipped"}:
            completed_numbers.append(step.step_number)
            execution_state.save_execution_state(repo_path, completed_numbers, results)

    return results


def _run_step_command(
    step: SetupStep,
    repo_path: str,
    command: str,
    *,
    repo_hints: Optional[dict] = None,
) -> StepResult:
    """Run a command and map result to StepResult."""
    timeout = _command_timeout(command)
    code, stdout, stderr = run_command(command, repo_path, timeout=timeout)
    combined = _combine_output(stdout, stderr)
    note = automation_note(step, command)
    if note:
        combined = f"{note}\n{combined}".strip() if combined else note

    if "init_secrets" in command:
        apply_init_secrets_output(repo_path, combined)

    if "make dev" in command and code == 124:
        return StepResult(
            step_number=step.step_number,
            title=step.title,
            category=step.category,
            status="success",
            output=f"Dev server started (probe timeout after {timeout}s).\n{combined}".strip(),
        )

    if command.startswith("curl") and code == 0:
        return StepResult(
            step_number=step.step_number,
            title=step.title,
            category=step.category,
            status="success",
            output=combined or "Local endpoint reachable.",
        )

    return StepResult(
        step_number=step.step_number,
        title=step.title,
        category=step.category,
        status="success" if code == 0 else "failed",
        output=combined or None,
        error=None if code == 0 else f"Exit code {code}",
    )


def _execute_safe_step(
    step: SetupStep,
    repo_path: str,
    *,
    dry_run: bool,
    repo_hints: Optional[dict] = None,
) -> StepResult:
    command = infer_automation_command(step, repo_hints) or step.command
    if not command:
        return StepResult(
            step_number=step.step_number,
            title=step.title,
            category=step.category,
            status="skipped",
            output="No command specified.",
        )

    if dry_run:
        return StepResult(
            step_number=step.step_number,
            title=step.title,
            category=step.category,
            status="skipped",
            output=f"[dry-run] Would run: {command}",
        )

    return _run_step_command(step, repo_path, command, repo_hints=repo_hints)


def _execute_confirmation_step(
    step: SetupStep,
    repo_path: str,
    confirm: ConfirmCallback,
    *,
    dry_run: bool,
    repo_hints: Optional[dict] = None,
    auto_yes: bool = False,
) -> StepResult:
    command = infer_automation_command(step, repo_hints) or step.command

    if dry_run:
        return StepResult(
            step_number=step.step_number,
            title=step.title,
            category=step.category,
            status="skipped",
            output=f"[dry-run] Would prompt for confirmation: {command or step.title}",
        )

    # Instruction-only local probes (e.g. curl /admin) can run without y/n when --yes
    if auto_yes and command and command.startswith("curl"):
        return _run_step_command(step, repo_path, command, repo_hints=repo_hints)

    if not confirm(step):
        return StepResult(
            step_number=step.step_number,
            title=step.title,
            category=step.category,
            status="skipped",
            output="User declined confirmation.",
        )

    if not command:
        return StepResult(
            step_number=step.step_number,
            title=step.title,
            category=step.category,
            status="success",
            output="Confirmed (manual step — no automatable local command).",
        )

    return _run_step_command(step, repo_path, command, repo_hints=repo_hints)


def _execute_credential_step(
    step: SetupStep,
    repo_path: str,
    credential: CredentialCallback,
    *,
    dry_run: bool,
) -> StepResult:
    if dry_run:
        return StepResult(
            step_number=step.step_number,
            title=step.title,
            category=step.category,
            status="skipped",
            output=f"[dry-run] Would prompt for credential: {step.credential_name}",
        )

    if not step.credential_name:
        return StepResult(
            step_number=step.step_number,
            title=step.title,
            category=step.category,
            status="failed",
            error="Missing credential_name on requires_credential step.",
        )

    value = credential(step)
    if not value:
        return StepResult(
            step_number=step.step_number,
            title=step.title,
            category=step.category,
            status="skipped",
            output="Credential not provided.",
        )

    apply_credential_to_env(step.credential_name, value)

    env_updates = {step.credential_name: value}
    if step.credential_name == "BASIC_AUTH_PASSWORD":
        env_updates.setdefault("BASIC_AUTH_USER", "admin")
    if step.credential_name == "PLATFORM_ADMIN_PASSWORD":
        env_updates.setdefault("PLATFORM_ADMIN_EMAIL", "admin@localhost.dev")
    update_env_file(repo_path, env_updates)

    if step.command:
        timeout = _command_timeout(step.command)
        code, stdout, stderr = run_command(step.command, repo_path, timeout=timeout)
        combined = _combine_output(stdout, stderr)
        if "init_secrets" in step.command:
            apply_init_secrets_output(repo_path, combined)
        return StepResult(
            step_number=step.step_number,
            title=step.title,
            category=step.category,
            status="success" if code == 0 else "failed",
            output=f"Credential set for {step.credential_name}.\n{combined}".strip(),
            error=None if code == 0 else f"Exit code {code}",
        )

    return StepResult(
        step_number=step.step_number,
        title=step.title,
        category=step.category,
        status="success",
        output=f"Credential set for {step.credential_name} (written to .env).",
    )


def _combine_output(stdout: str, stderr: str) -> str:
    parts = []
    if stdout.strip():
        parts.append(stdout.strip())
    if stderr.strip():
        parts.append(stderr.strip())
    return "\n".join(parts)
