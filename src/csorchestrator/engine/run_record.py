"""The run record (B2, B17): what happened in a run, as JSON, written when it ends. Informational only: nothing
reads it to decide what runs."""

import json
from pathlib import Path
from typing import Any, assert_never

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
)
from csorchestrator.domain.key import StepKey

RUNS = Path(".csorchestrator") / "runs"


def _step(key: StepKey) -> dict[str, Any]:
    return {"id": key.id, "scope": key.scope.describe()}


def _diagnostic(d: Diagnostic) -> dict[str, Any]:
    step = _step(d.step) if d.step is not None else None
    return {"level": d.level.value, "code": str(d.code), "message": d.message, "step": step, "hint": d.hint}


class RunRecordSink:
    """A sink: collects the steps' outcomes, writes ``<workspace>/.csorchestrator/runs/<run id>.json`` at the end."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self._record: dict[str, Any] = {}
        self.path: Path | None = None

    def __call__(self, event: RunEvent) -> None:
        match event:
            case RunStarted(run_id=run_id, plan=plan):
                self._record = {"run_id": run_id, "profile": plan.profile.name, "steps": [], "notices": []}
            case StepStarted() | StepOutput():
                pass  # the record keeps outcomes, not the log
            case StepFinished():
                self._record["steps"].append(
                    {
                        "step": _step(event.step),
                        "action": event.action,
                        "status": event.status.value,
                        "duration_s": round(event.duration_s, 3),
                        "diagnostics": [_diagnostic(d) for d in event.diagnostics],
                    }
                )
            case StepSkipped(step=step, reason=reason):
                self._record["steps"].append({"step": _step(step), "status": "skipped", "reason": reason.value})
            case StepReused(step=step, by=by):
                self._record["steps"].append({"step": _step(step), "status": "reused", "by": _step(by)})
            case RunNotice(diagnostic=diagnostic):
                self._record["notices"].append(_diagnostic(diagnostic))
            case RunFinished():
                self._record |= {
                    "status": event.status.value,
                    "duration_s": round(event.duration_s, 3),
                    "diagnostics": [_diagnostic(d) for d in event.diagnostics],
                }
                self.path = self.workspace / RUNS / f"{event.run_id}.json"
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self._record, indent=2) + "\n", encoding="utf-8")
            case _:  # pragma: no cover - mypy proves every event is matched
                assert_never(event)
