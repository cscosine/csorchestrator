"""The plain console sink: one line per event, the steps' output indented under them (with its step when several
run at once), problems of the run itself on stderr as they happen; the errors of the steps that failed again at the
end, under the run's outcome: the last thing on the screen."""

import sys
from typing import TextIO, assert_never

from csorchestrator.domain.diagnostic import Diagnostic, Level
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
from csorchestrator.domain.key import StepKey


def diagnostic_lines(diagnostics: tuple[Diagnostic, ...]) -> list[str]:
    lines = []
    for d in diagnostics:
        lines.append(f"  {d.level.value}: {d.message} [{d.code}]")
        if d.hint:
            lines.append(f"    hint: {d.hint}")
    return lines


def on_configurations(action: str, configurations: tuple[str, ...]) -> str:
    """An action and what it runs on: ``build: debug, release``."""
    return f"{action}: {', '.join(configurations)}" if configurations else action


class ConsoleSink:
    def __init__(self, out: TextIO | None = None, err: TextIO | None = None) -> None:
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self._running: set[StepKey] = set()  # the bus calls a sink one event at a time
        self._errors: list[tuple[StepKey, tuple[Diagnostic, ...]]] = []  # of the steps that failed

    def __call__(self, event: RunEvent) -> None:
        target, lines = self.out, self._lines(event)
        if isinstance(event, RunNotice) or (isinstance(event, StepOutput) and event.stream is Stream.STDERR):
            target = self.err
        print("\n".join(lines), file=target, flush=True)

    def _lines(self, event: RunEvent) -> list[str]:
        match event:
            case RunStarted(run_id=run_id, plan=plan):
                return [f"run {run_id}: profile {plan.profile.name}, {len(plan.selected)} step(s)"]
            case StepStarted(step=step, action=action, configurations=configurations):
                self._running.add(step)
                return [f"> {step.describe()} ({on_configurations(action, tuple(c.name for c in configurations))})"]
            case StepOutput(step=step, line=line):
                return [f"  | {step.describe()}: {line}" if len(self._running) > 1 else f"  | {line}"]
            case StepFinished():
                self._running.discard(event.step)
                errors = tuple(d for d in event.diagnostics if d.level is Level.ERROR)
                if errors:
                    self._errors.append((event.step, errors))
                name = event.step.describe()
                head = f"< {name} ({event.action}) {event.status.value} ({event.duration_s:.1f}s)"
                return [head, *diagnostic_lines(event.diagnostics)]
            case StepSkipped(step=step, reason=reason):
                return [f"- {step.describe()} skipped: {reason.describe()}"]
            case StepReused(step=step, by=by):
                return [f"= {step.describe()}: done by {by.describe()}"]
            case RunNotice(diagnostic=diagnostic):
                notice = diagnostic_lines((diagnostic,))
                notice[0] = "!" + notice[0][1:]  # "! error: ...": stands out from the steps' lines
                return notice
            case RunFinished(run_id=run_id, status=status, duration_s=duration_s, diagnostics=diagnostics):
                again = [line for step, errors in self._errors for line in (step.describe(), *diagnostic_lines(errors))]
                return [f"run {run_id}: {status.value} ({duration_s:.1f}s)", *diagnostic_lines(diagnostics), *again]
            case _:  # pragma: no cover - mypy proves every event is matched
                assert_never(event)
