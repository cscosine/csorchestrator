"""A run as Markdown (B10), to paste in an issue, a message or a note: made from its record, so of a past run too. The
command line (``run --markdown``, ``runs show --markdown``) and the GUI write the same text.

The result first, then what failed with its errors, hints and the last lines of its output, the warnings, and the table
of the steps. The steps that did not run are counted by reason, not listed: a profile leaves out most of a matrix.
"""

import re
from collections import Counter, deque
from collections.abc import Iterable, Sequence
from pathlib import Path

from csorchestrator.domain.diagnostic import Level
from csorchestrator.engine.console import on_configurations
from csorchestrator.engine.history import RecordedDiagnostic, RecordedRun, RecordedStep
from csorchestrator.engine.run_record import RunState, StepOutcome

OUTPUT_LINES = 30
"""The last lines of a failed action's output in the report."""
_RESULTS = {
    RunState.RUNNING: "not finished",
    RunState.SUCCESS: "succeeded",
    RunState.FAILED: "failed",
    RunState.INTERRUPTED: "interrupted",
}
_NOT_DONE = frozenset({StepOutcome.FAILED, StepOutcome.INTERRUPTED})
_MARKUP = re.compile(r"[\\`*<]|(?<![A-Za-z0-9])_|_(?![A-Za-z0-9])|\](?=[(\[])")
"""What Markdown or HTML would take as its own: not a ``_`` inside a name, nor a step's ``[variant]``, left readable."""
_COLOURS = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def markdown(run: RecordedRun) -> str:
    """The report of ``run``; it ends with a newline."""
    project = " ".join(p for p in (run.project, run.version) if p) or "run"
    blocks = [
        f"# {_text(project)}: {_RESULTS[run.state]}",
        "\n".join(
            [
                f"- Profile: {_code(run.profile)}",
                f"- Started: {run.started}",
                f"- Duration: {duration(run.duration_s)}",
                f"- Run: {_code(run.run_id)}",
            ]
        ),
    ]
    failed = [s for s in run.steps if s.outcome in _NOT_DONE]
    errors = [d for d in (*run.diagnostics, *run.notices) if d.level is Level.ERROR]
    if failed or errors:
        blocks.append("## Failures")
        if errors:
            blocks.append(_diagnostics(errors))
        for step in failed:
            blocks += _failure(step)
    warnings = _warnings(run, failed)
    if warnings:
        blocks += ["## Warnings", "\n".join(warnings)]
    blocks += ["## Steps", *_steps(run.steps)]
    return "\n\n".join(blocks) + "\n"


def duration(seconds: float | None) -> str:
    """``4.2 s``, ``3 min 12 s``, ``1 h 04 min``; ``-`` when not known."""
    if seconds is None:
        return "-"
    if round(seconds, 1) < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(round(seconds), 60)
    if minutes < 60:
        return f"{minutes} min {rest:02d} s"
    return f"{minutes // 60} h {minutes % 60:02d} min"


def _failure(step: RecordedStep) -> list[str]:
    blocks = [f"### {_text(step.label)}: {step.outcome.value}"]
    if step.action is not None:
        ran = _text(on_configurations(step.action, step.configurations))
        blocks.append(f"Action {ran}, after {duration(step.duration_s)}.")
    if step.diagnostics:
        blocks.append(_diagnostics(step.diagnostics))
    if step.log is not None:
        blocks += _output(step.log)
    return blocks


def _output(log: Path) -> list[str]:
    lines: deque[str] = deque(maxlen=OUTPUT_LINES)
    total = 0
    try:
        with log.open(encoding="utf-8", errors="replace") as file:
            for line in file:
                lines.append(_COLOURS.sub("", line).rstrip())
                total += 1
    except OSError as e:
        return [f"Its output cannot be read: {_text(e.strerror or str(e))}."]
    if not total:
        return []
    said = f"The last {len(lines)} of {total} lines of its output:" if total > len(lines) else "Its output:"
    return [said, _fenced(lines)]


def _warnings(run: RecordedRun, failed: Sequence[RecordedStep]) -> list[str]:
    """Of the run, then of the steps that did not fail (a failed one says its own above)."""
    found = [("", d) for d in (*run.diagnostics, *run.notices)]
    steps = [(f"{s.label}: ", d) for s in run.steps if s not in failed for d in s.diagnostics]
    return [_diagnostic(d, where) for where, d in (*found, *steps) if d.level is Level.WARNING]


def _diagnostics(diagnostics: Iterable[RecordedDiagnostic]) -> str:
    return "\n".join(_diagnostic(d, f"{d.level.value}: ") for d in diagnostics)


def _diagnostic(d: RecordedDiagnostic, where: str) -> str:
    """``where``: what comes before its message."""
    hint = f"\n  - hint: {_text(d.hint)}" if d.hint else ""
    return f"- {_text(where + d.message)} ({_code(d.code)}){hint}"


def _steps(steps: Sequence[RecordedStep]) -> list[str]:
    skipped = Counter(s.reason or "no reason recorded" for s in steps if s.outcome is StepOutcome.SKIPPED)
    ran = [s for s in steps if s.outcome is not StepOutcome.SKIPPED]
    blocks = []
    if ran:
        rows = ["| Step | Variant | Action | Result | Duration |", "|---|---|---|---|---:|"]
        blocks.append("\n".join([*rows, *(_row(s) for s in ran)]))
    if skipped:
        reasons = ", ".join(f"{count} {_text(reason)}" for reason, count in skipped.most_common())
        blocks.append(f"Not run: {reasons}.")
    return blocks or ["None."]


def _row(step: RecordedStep) -> str:
    result = f"done by {step.by}" if step.outcome is StepOutcome.REUSED else step.outcome.value
    action = on_configurations(step.action, step.configurations) if step.action is not None else ""
    cells = (step.step_id, step.variant or "", action, result, duration(step.duration_s))
    return "| " + " | ".join(_text(c).replace("|", "\\|") for c in cells) + " |"


def _text(text: str) -> str:
    """On one line, its markup escaped."""
    return _MARKUP.sub(lambda m: "\\" + m[0], " ".join(text.split()))


def _code(text: str) -> str:
    fence = "`" * (_longest_fence((text,)) + 1)
    pad = " " if "`" in text else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _fenced(lines: Iterable[str]) -> str:
    lines = tuple(lines)
    fence = "`" * max(3, _longest_fence(lines) + 1)
    return "\n".join([f"{fence}text", *lines, fence])


def _longest_fence(lines: Iterable[str]) -> int:
    return max((len(m) for line in lines for m in re.findall("`+", line)), default=0)
