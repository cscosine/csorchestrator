"""How the shells write the view-model's state: the same words and marks in the TUI and the GUI, without a toolkit."""

from collections.abc import Sequence
from enum import Enum
from typing import assert_never

from csorchestrator.application.view_model import RunPhase, RunView, Shown, StepRow, StepStatus
from csorchestrator.domain.diagnostic import Level
from csorchestrator.domain.plan import Decision, Reused, Selected, Skipped
from csorchestrator.domain.step import Action

STATUS_MARKS = {
    StepStatus.PENDING: "·",
    StepStatus.RUNNING: "▶",
    StepStatus.SUCCESS: "✔",
    StepStatus.FAILED: "✘",
    StepStatus.INTERRUPTED: "■",
    StepStatus.SKIPPED: "–",
    StepStatus.REUSED: "=",
}


class Tone(Enum):
    """What a colour means; each shell maps it to its own colour."""

    NEUTRAL = "neutral"
    ACTIVE = "active"
    GOOD = "good"
    BAD = "bad"
    MUTED = "muted"


STATUS_TONES = {
    StepStatus.PENDING: Tone.NEUTRAL,
    StepStatus.RUNNING: Tone.ACTIVE,
    StepStatus.SUCCESS: Tone.GOOD,
    StepStatus.FAILED: Tone.BAD,
    StepStatus.INTERRUPTED: Tone.BAD,
    StepStatus.SKIPPED: Tone.MUTED,
    StepStatus.REUSED: Tone.MUTED,
}

PHASE_TONES = {
    RunPhase.IDLE: Tone.NEUTRAL,
    RunPhase.RUNNING: Tone.ACTIVE,
    RunPhase.STOPPING: Tone.ACTIVE,
    RunPhase.SUCCESS: Tone.GOOD,
    RunPhase.FAILED: Tone.BAD,
    RunPhase.INTERRUPTED: Tone.BAD,
    RunPhase.UNFINISHED: Tone.MUTED,
}


def decision_mark(decision: Decision | None) -> str:
    """``+`` runs, ``-`` skipped, ``=`` done by another step, as ``describe``."""
    match decision:
        case None:
            return " "
        case Selected():
            return "+"
        case Skipped():
            return "-"
        case Reused():
            return "="
        case _:  # pragma: no cover - mypy proves every decision is matched
            assert_never(decision)


def duration(seconds: float | None) -> str:
    return f"{seconds:.1f}s" if seconds is not None else ""


def status_text(row: StepRow) -> str:
    """The status column: what the run did with the step, else how it ended last time."""
    if row.status is None:
        return f"last: {row.last.outcome.value}" if row.last is not None else ""
    text = row.status.value
    if row.status is StepStatus.RUNNING and row.action is not None:
        text += f" ({row.action})"
    return text


def tone(row: StepRow) -> Tone:
    return STATUS_TONES[row.status] if row.status is not None else Tone.MUTED


def row_line(row: StepRow, *, short: bool = False) -> str:
    """One line per step: decision, status mark, name, status, duration. ``short``: drawn under its step id, the
    name of its scope is enough."""
    mark = STATUS_MARKS[row.status] if row.status is not None else " "
    name = row.key.scope.describe() if short else row.label
    parts = [f"{decision_mark(row.decision)} {mark} {name}", status_text(row), duration(row.duration_s)]
    return "  ".join(p for p in parts if p)


def action_label(action: Action) -> str:
    return f"{action.name} ⚠" if action.destructive else action.name


def diagnostic_lines(diagnostics: tuple[Shown, ...]) -> list[str]:
    lines = []
    for d in diagnostics:
        lines.append(f"{d.level.value}: {d.message} [{d.code}]")
        if d.hint:
            lines.append(f"  hint: {d.hint}")
    return lines


def has_errors(diagnostics: tuple[Shown, ...]) -> bool:
    return any(d.level is Level.ERROR for d in diagnostics)


def step_details(row: StepRow) -> list[str]:
    """What the detail pane shows for a step."""
    lines = [row.label + (f": {row.title}" if row.title else "")]
    if row.decision is not None:
        lines.append(f"plan: {row.decision.describe()}")
    if row.status is not None:
        status = row.status.value
        if row.skip_reason is not None:
            status += f" ({row.skip_reason.describe()})"
        if row.reused_by is not None:
            status += f" (done by {row.reused_by.describe()})"
        lines.append(f"status: {status}" + (f", {duration(row.duration_s)}" if row.duration_s is not None else ""))
    if row.last is not None:
        lines.append(f"last run: {row.last.outcome.value}, run {row.last.run_id}")
    if row.tags:
        lines.append("tags: " + ", ".join(sorted(row.tags)))
    if row.log_dropped:
        lines.append(f"log: the first {row.log_dropped} line(s) are only in the run folder")
    return [*lines, *diagnostic_lines(row.diagnostics)]


def run_line(run: RunView) -> str:
    """The status line of the run."""
    if run.phase is RunPhase.IDLE:
        return "no run yet: choose a profile, then run"
    parts = [f"run {run.run_id or '…'}", f"profile {run.profile}", run.phase.value, duration(run.duration_s)]
    if run.notices:
        parts.append(f"{len(run.notices)} notice(s)")
    return "  ".join(p for p in parts if p)


def selection_details(rows: Sequence[StepRow]) -> list[str]:
    """The details of the selected steps: one step, or every variant of a step id, one after the other."""
    lines: list[str] = []
    for row in rows:
        lines += ([""] if lines else []) + step_details(row)
    return lines


def common_extras(rows: Sequence[StepRow]) -> tuple[Action, ...]:
    """The extras every selected step has (by name): what a button can run on all of them."""
    if not rows:
        return ()
    return tuple(a for a in rows[0].extras if all(r.action_named(a.name) for r in rows[1:]))


def log_prefix(row: StepRow, group: bool) -> str:
    """Before each log line of a step shown with the other variants of its id: its variant."""
    return f"[{row.key.scope.describe()}] " if group else ""


def view_line(run: RunView, viewing: str | None) -> str:
    """The run line, saying when a past run is shown (read only)."""
    return f"past run, read only: {run_line(run)}" if viewing is not None else run_line(run)
