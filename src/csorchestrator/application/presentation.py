"""How the shells write the view-model's state: the same words and marks in the TUI and the GUI, without a toolkit."""

from collections.abc import Sequence
from enum import Enum
from typing import assert_never

from csorchestrator.application.view_model import GroupNode, RunPhase, RunView, Shown, StepRow, StepStatus
from csorchestrator.domain.checkout import CheckoutMode
from csorchestrator.domain.diagnostic import Level
from csorchestrator.domain.plan import Decision, Reused, Selected, Skipped
from csorchestrator.domain.step import Action
from csorchestrator.engine.clean import Area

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


STEP_MODES: tuple[tuple[str, CheckoutMode | None], ...] = (
    ("mode: no choice here", None),
    *((f"mode: {m.value}", m) for m in CheckoutMode),
)
"""The mode of the selected checkouts, over every other choice; none: no choice made here."""

STEP_DEPTHS: tuple[tuple[str, int | None], ...] = (
    ("depth: no choice here", None),
    ("depth: the full history", 0),
    ("depth: the last commit", 1),
)
"""The depth of the selected checkouts, over every other choice; none: no choice made here."""


CLEAN_CHOICES: tuple[tuple[str, str, Area | None], ...] = (
    ("history", "the run history", None),
    ("src", "the checkouts (src)", Area.SRC),
    ("all", "the workspace, the run history kept", Area.ALL),
)
"""The shells' Clean menu: a value, its label, the area (``None``: the run history)."""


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
    if row.checkout is not None:
        lines += row.checkout.preview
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


def log_prefix(row: StepRow, shown: Sequence[StepRow]) -> str:
    """Before each log line of a step shown with others: its variant (the variants of one id), else its name (a
    group)."""
    if len(shown) <= 1:
        return ""
    if len({r.key.id for r in shown}) == 1:
        return f"[{row.key.scope.describe()}] "
    return f"[{row.label}] "


def group_line(group: GroupNode, rows: Sequence[StepRow]) -> str:
    """A group: its name, how many steps, how many in each status (``checkout  6 steps  4 ✔ 1 ▶ 1 ·``)."""
    counts: dict[StepStatus, int] = {}
    for row in rows:
        if row.status is not None:
            counts[row.status] = counts.get(row.status, 0) + 1
    marks = " ".join(f"{n} {STATUS_MARKS[status]}" for status, n in counts.items())
    return "  ".join(p for p in (group.group, f"{len(rows)} steps", marks) if p)


def chosen_mode(rows: Sequence[StepRow]) -> CheckoutMode | None:
    """The mode chosen here for every selected checkout, when it is the same for all."""
    chosen = {r.checkout.chosen for r in rows if r.checkout is not None}
    return chosen.pop() if len(chosen) == 1 else None


def chosen_depth(rows: Sequence[StepRow]) -> int | None:
    """The depth chosen here for every selected checkout, when it is the same for all."""
    chosen = {r.checkout.chosen_depth for r in rows if r.checkout is not None}
    return chosen.pop() if len(chosen) == 1 else None


def chosen_ref(rows: Sequence[StepRow]) -> str:
    """The ref chosen here for every selected checkout, when it is the same for all; else empty."""
    chosen = {r.checkout.chosen_ref for r in rows if r.checkout is not None}
    return (chosen.pop() or "") if len(chosen) == 1 else ""


def chosen_path(rows: Sequence[StepRow]) -> str:
    """One's own checkout chosen here, for the one selected checkout; else empty (one folder is one checkout)."""
    if len(rows) != 1 or rows[0].checkout is None or rows[0].checkout.chosen_path is None:
        return ""
    return str(rows[0].checkout.chosen_path)


def known_refs(rows: Sequence[StepRow]) -> tuple[str, ...]:
    """The branches and tags the selected checkouts know: what the ref field suggests."""
    return tuple(sorted({ref for r in rows if r.checkout is not None for ref in r.checkout.known_refs}))


def all_checkouts(rows: Sequence[StepRow]) -> bool:
    return bool(rows) and all(r.checkout is not None for r in rows)


def view_line(run: RunView, viewing: str | None) -> str:
    """The run line, saying when a past run is shown (read only)."""
    return f"past run, read only: {run_line(run)}" if viewing is not None else run_line(run)
