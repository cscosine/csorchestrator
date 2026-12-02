"""The plain console sink: one line per event, the steps' output indented under them, problems of the run itself
on stderr as they happen."""

import sys
from typing import TextIO, assert_never

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.events import (
    RunEvent,
    RunFinished,
    RunNotice,
    RunStarted,
    StepFinished,
    StepOutput,
    StepReused,
    StepSkipped,
    StepStarted,
    Stream,
)


def _diagnostic_lines(diagnostics: tuple[Diagnostic, ...]) -> list[str]:
    lines = []
    for d in diagnostics:
        lines.append(f"  {d.level.value}: {d.message} [{d.code}]")
        if d.hint:
            lines.append(f"    hint: {d.hint}")
    return lines


class ConsoleSink:
    def __init__(self, out: TextIO | None = None, err: TextIO | None = None) -> None:
        self.out = out or sys.stdout
        self.err = err or sys.stderr

    def __call__(self, event: RunEvent) -> None:
        target, lines = self.out, self._lines(event)
        if isinstance(event, RunNotice) or (isinstance(event, StepOutput) and event.stream is Stream.STDERR):
            target = self.err
        print("\n".join(lines), file=target, flush=True)

    def _lines(self, event: RunEvent) -> list[str]:
        match event:
            case RunStarted(run_id=run_id, plan=plan):
                return [f"run {run_id}: profile {plan.profile.name}, {len(plan.selected)} step(s)"]
            case StepStarted(step=step, action=action):
                return [f"> {step.describe()} ({action})"]
            case StepOutput(line=line):
                return [f"  | {line}"]
            case StepFinished():
                name = event.step.describe()
                head = f"< {name} ({event.action}) {event.status.value} ({event.duration_s:.1f}s)"
                return [head, *_diagnostic_lines(event.diagnostics)]
            case StepSkipped(step=step, reason=reason):
                return [f"- {step.describe()} skipped: {reason.describe()}"]
            case StepReused(step=step, by=by):
                return [f"= {step.describe()}: done by {by.describe()}"]
            case RunNotice(diagnostic=diagnostic):
                notice = _diagnostic_lines((diagnostic,))
                notice[0] = "!" + notice[0][1:]  # "! error: ...": stands out from the steps' lines
                return notice
            case RunFinished(run_id=run_id, status=status, duration_s=duration_s, diagnostics=diagnostics):
                return [f"run {run_id}: {status.value} ({duration_s:.1f}s)", *_diagnostic_lines(diagnostics)]
            case _:  # pragma: no cover - mypy proves every event is matched
                assert_never(event)
