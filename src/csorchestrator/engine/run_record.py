"""The run folder (B2, B17): ``<workspace>/.csorchestrator/runs/<run id>/``, what happened in a run.

- ``record.json``: the outcome of each step and action (status, duration, diagnostics, its log), the run's notices
  and outcome; written when the run starts (state ``running``) and when it ends, each time whole (atomic).
- ``logs/<n>.<m>-<step>.<action>.log``: every line of a step's action, stdout and stderr as they came, written as they
  come (a crash keeps everything up to it). ``n``: the step's position in the plan, ``m``: the action's position in
  the step, each with as many digits as the plan needs, so that the files sort in the order they ran.

Informational only: nothing reads it to decide what runs (B17). ``RunHistory`` reads, prunes and cleans the folders.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, assert_never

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
from csorchestrator.domain.plan import Plan
from csorchestrator.domain.step import Step
from csorchestrator.foundation.files import write_text_atomic

RUNS = Path(".csorchestrator") / "runs"
RECORD = "record.json"
LOGS = "logs"
RUNNING = "running"  # the state of a run that has not ended (or never will: a crash)
_UNSAFE = set('<>:"/\\|?*')


@dataclass(frozen=True)
class Numbering:
    """The widths of the numbers of a plan: the steps, and the actions of the step with the most."""

    step_width: int
    action_width: int

    @staticmethod
    def of(plan: Plan) -> "Numbering":
        most = max((len(e.actions) for e in plan.entries), default=1)
        return Numbering(len(str(len(plan.entries))), len(str(max(most, 1))))


def log_name(numbering: Numbering, number: int, action_number: int, step: StepKey, action: str) -> str:
    """``03.1-build_csCore [debug].build.log``: the characters a file name cannot hold become ``_``."""
    label = "".join("_" if c in _UNSAFE or ord(c) < 32 else c for c in step.describe()).strip(" .")
    prefix = f"{number:0{numbering.step_width}d}.{action_number:0{numbering.action_width}d}"
    return f"{prefix}-{label}.{action}.log"


def _step(key: StepKey) -> dict[str, Any]:
    return {"id": key.id, "scope": key.scope.describe(), "label": key.describe()}


def _diagnostic(d: Diagnostic) -> dict[str, Any]:
    step = _step(d.step) if d.step is not None else None
    return {"level": d.level.value, "code": str(d.code), "message": d.message, "step": step, "hint": d.hint}


class RunRecordSink:
    """A sink: writes the run folder of each run it sees."""

    def __init__(self, workspace: Path, origins: Mapping[str, Mapping[str, str]] | None = None) -> None:
        """``origins``: per step id, where each of its settings comes from (``profile mine``); absent: the
        recipe."""
        self.workspace = workspace
        self.origins = origins or {}
        self.folder: Path | None = None
        self._record: dict[str, Any] = {}
        self._numbers: dict[StepKey, int] = {}
        self._action_numbers: dict[tuple[StepKey, str], int] = {}
        self._numbering = Numbering(1, 1)
        self._logs: dict[tuple[StepKey, str], IO[str]] = {}
        self._log_paths: dict[tuple[StepKey, str], str] = {}
        self._current: dict[StepKey, str] = {}

    def _settings(self, step: Step) -> dict[str, Any]:
        values = [{"name": n, "value": v, "from": self._origin(step.id, n)} for n, v in step.settings()]
        return {"step": _step(step.key), "values": values}

    def _origin(self, step_id: str, name: str) -> str:
        origins = self.origins.get(step_id, {})
        return origins.get("path" if name == "folder" else name, "recipe")

    @property
    def path(self) -> Path | None:
        """The record of the last run seen."""
        return self.folder / RECORD if self.folder is not None else None

    def __call__(self, event: RunEvent) -> None:
        match event:
            case RunStarted(run_id=run_id, plan=plan):
                self.folder = self.workspace / RUNS / run_id
                self._numbers = {e.step.key: i for i, e in enumerate(plan.entries, start=1)}
                self._action_numbers = {
                    (e.step.key, a.name): j for e in plan.entries for j, a in enumerate(e.actions, start=1)
                }
                self._numbering = Numbering.of(plan)
                self._record = {
                    "run_id": run_id,
                    "profile": plan.profile.name,
                    "started": datetime.now(UTC).isoformat(timespec="seconds"),
                    "state": RUNNING,
                    "steps": [],
                    "notices": [],
                    "settings": [
                        {
                            "step": _step(e.step.key),
                            "values": [
                                {"name": n, "value": v, "from": self._origin(e.step.id, n)}
                                for n, v in e.step.settings()
                            ],
                        }
                        for e in plan.entries
                        if e.step.settings()
                    ],
                }
                self._write()
            case StepStarted(step=step, action=action):
                self._current[step] = action
            case StepOutput(step=step, line=line):
                self._log(step, self._current.get(step, "run")).write(line + "\n")
            case StepFinished():
                key = (event.step, event.action)
                log = self._logs.pop(key, None)
                if log is not None:
                    log.close()
                self._record["steps"].append(
                    {
                        "number": self._numbers.get(event.step, 0),
                        "step": _step(event.step),
                        "action_number": self._action_numbers.get(key, 0),
                        "action": event.action,
                        "status": event.status.value,
                        "duration_s": round(event.duration_s, 3),
                        "diagnostics": [_diagnostic(d) for d in event.diagnostics],
                        "log": self._log_paths.get(key),
                    }
                )
            case StepSkipped(step=step, reason=reason):
                self._record["steps"].append(
                    {
                        "number": self._numbers.get(step, 0),
                        "step": _step(step),
                        "status": "skipped",
                        "reason": reason.value,
                    }
                )
            case StepReused(step=step, by=by):
                self._record["steps"].append(
                    {"number": self._numbers.get(step, 0), "step": _step(step), "status": "reused", "by": _step(by)}
                )
            case RunNotice(diagnostic=diagnostic):
                self._record["notices"].append(_diagnostic(diagnostic))
            case RunFinished():
                for log in self._logs.values():
                    log.close()
                self._logs.clear()
                self._record |= {
                    "state": event.status.value,
                    "duration_s": round(event.duration_s, 3),
                    "diagnostics": [_diagnostic(d) for d in event.diagnostics],
                }
                self._write()
            case _:  # pragma: no cover - mypy proves every event is matched
                assert_never(event)

    def _log(self, step: StepKey, action: str) -> IO[str]:
        key = (step, action)
        log = self._logs.get(key)
        if log is None:
            assert self.folder is not None  # a step's output comes after RunStarted
            number, action_number = self._numbers.get(step, 0), self._action_numbers.get(key, 0)
            relative = f"{LOGS}/{log_name(self._numbering, number, action_number, step, action)}"
            path = self.folder / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            log = path.open("a", encoding="utf-8", buffering=1)  # line-buffered: a crash keeps the lines
            self._logs[key] = log
            self._log_paths[key] = relative
        return log

    def _write(self) -> None:
        assert self.folder is not None
        write_text_atomic(self.folder / RECORD, json.dumps(self._record, indent=2) + "\n")
