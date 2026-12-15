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
from enum import Enum, StrEnum
from pathlib import Path
from typing import IO, Any, assert_never

from csorchestrator.domain.checkout import chosen_by
from csorchestrator.domain.configuration import Configuration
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
from csorchestrator.domain.step import DEFAULT_ACTION, Step
from csorchestrator.domain.workspace import STATE_FOLDER
from csorchestrator.foundation.files import write_text_atomic

RUNS = Path(STATE_FOLDER) / "runs"
RECORD = "record.json"
LOGS = "logs"
FROM_RECIPE = "recipe"
"""Where a value comes from when no choice changed it."""
_UNSAFE = set('<>:"/\\|?*')


class RecordKey(StrEnum):
    """The keys of ``record.json``: written here, read back by ``engine.history``."""

    RUN_ID = "run_id"
    PROJECT = "project"
    VERSION = "version"
    PROFILE = "profile"
    STARTED = "started"
    STATE = "state"
    DURATION = "duration_s"
    STEPS = "steps"
    NOTICES = "notices"
    DIAGNOSTICS = "diagnostics"
    SETTINGS = "settings"
    # a step, an action of a step
    NUMBER = "number"
    STEP = "step"
    ACTION_NUMBER = "action_number"
    ACTION = "action"
    CONFIGURATIONS = "configurations"
    STATUS = "status"
    REASON = "reason"
    BY = "by"
    LOG = "log"
    # a step's identity
    ID = "id"
    SCOPE = "scope"
    LABEL = "label"
    VARIANT = "variant"
    # a diagnostic
    LEVEL = "level"
    CODE = "code"
    MESSAGE = "message"
    HINT = "hint"
    # a value a run used
    VALUES = "values"
    NAME = "name"
    VALUE = "value"
    FROM = "from"


class RunState(Enum):
    RUNNING = "running"  # not ended: still running, or stopped by a crash
    SUCCESS = "success"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


class StepOutcome(Enum):
    SUCCESS = "success"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    SKIPPED = "skipped"
    REUSED = "reused"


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
    step: dict[str, Any] = {
        RecordKey.ID: key.id,
        RecordKey.SCOPE: key.scope.describe(),
        RecordKey.LABEL: key.describe(),
    }
    variants = ", ".join(sorted(v.name for v in key.scope.variants()))
    return step | ({RecordKey.VARIANT: variants} if variants else {})


def _diagnostic(d: Diagnostic) -> dict[str, Any]:
    return {
        RecordKey.LEVEL: d.level.value,
        RecordKey.CODE: str(d.code),
        RecordKey.MESSAGE: d.message,
        RecordKey.STEP: _step(d.step) if d.step is not None else None,
        RecordKey.HINT: d.hint,
    }


class RunRecordSink:
    """A sink: writes the run folder of each run it sees."""

    def __init__(
        self,
        workspace: Path,
        origins: Mapping[str, Mapping[str, str]] | None = None,
        *,
        project: str | None = None,
        version: str | None = None,
    ) -> None:
        """``origins``: per step id, where each of its settings comes from (``profile mine``); absent: the
        recipe. ``project``, ``version``: the recipe's name, the version it releases (none: it releases nothing)."""
        self.workspace = workspace
        self.project = project
        self.version = version
        self.origins = origins or {}
        self.folder: Path | None = None
        self._record: dict[str, Any] = {}
        self._numbers: dict[StepKey, int] = {}
        self._action_numbers: dict[tuple[StepKey, str], int] = {}
        self._numbering = Numbering(1, 1)
        self._logs: dict[tuple[StepKey, str], IO[str]] = {}
        self._log_paths: dict[tuple[StepKey, str], str] = {}
        self._current: dict[StepKey, str] = {}
        self._configurations: dict[tuple[StepKey, str], tuple[Configuration, ...]] = {}

    def _settings(self, step: Step) -> dict[str, Any]:
        values = [
            {RecordKey.NAME: n, RecordKey.VALUE: v, RecordKey.FROM: self._origin(step.id, n)}
            for n, v in step.settings()
        ]
        return {RecordKey.STEP: _step(step.key), RecordKey.VALUES: values}

    def _origin(self, step_id: str, name: str) -> str:
        return self.origins.get(step_id, {}).get(chosen_by(name), FROM_RECIPE)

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
                    RecordKey.RUN_ID: run_id,
                    RecordKey.PROJECT: self.project,
                    RecordKey.VERSION: self.version,
                    RecordKey.PROFILE: plan.profile.name,
                    RecordKey.STARTED: datetime.now(UTC).isoformat(timespec="seconds"),
                    RecordKey.STATE: RunState.RUNNING.value,
                    RecordKey.STEPS: [],
                    RecordKey.NOTICES: [],
                    RecordKey.SETTINGS: [self._settings(e.step) for e in plan.entries if e.step.settings()],
                }
                self._write()
            case StepStarted(step=step, action=action, configurations=configurations):
                self._current[step] = action
                self._configurations[(step, action)] = configurations
            case StepOutput(step=step, line=line):
                self._log(step, self._current.get(step, DEFAULT_ACTION.name)).write(line + "\n")
            case StepFinished():
                key = (event.step, event.action)
                log = self._logs.pop(key, None)
                if log is not None:
                    log.close()
                done: dict[str, Any] = {
                    RecordKey.NUMBER: self._numbers.get(event.step, 0),
                    RecordKey.STEP: _step(event.step),
                    RecordKey.ACTION_NUMBER: self._action_numbers.get(key, 0),
                    RecordKey.ACTION: event.action,
                    RecordKey.STATUS: event.status.value,
                    RecordKey.DURATION: round(event.duration_s, 3),
                    RecordKey.DIAGNOSTICS: [_diagnostic(d) for d in event.diagnostics],
                    RecordKey.LOG: self._log_paths.get(key),
                }
                configurations = self._configurations.get(key, ())
                if configurations:
                    done[RecordKey.CONFIGURATIONS] = [c.name for c in configurations]
                self._steps().append(done)
            case StepSkipped(step=step, reason=reason):
                self._steps().append(
                    {
                        RecordKey.NUMBER: self._numbers.get(step, 0),
                        RecordKey.STEP: _step(step),
                        RecordKey.STATUS: StepOutcome.SKIPPED.value,
                        RecordKey.REASON: reason.value,
                    }
                )
            case StepReused(step=step, by=by):
                self._steps().append(
                    {
                        RecordKey.NUMBER: self._numbers.get(step, 0),
                        RecordKey.STEP: _step(step),
                        RecordKey.STATUS: StepOutcome.REUSED.value,
                        RecordKey.BY: _step(by),
                    }
                )
            case RunNotice(diagnostic=diagnostic):
                self._record[RecordKey.NOTICES].append(_diagnostic(diagnostic))
            case RunFinished():
                for log in self._logs.values():
                    log.close()
                self._logs.clear()
                self._record |= {
                    RecordKey.STATE: event.status.value,
                    RecordKey.DURATION: round(event.duration_s, 3),
                    RecordKey.DIAGNOSTICS: [_diagnostic(d) for d in event.diagnostics],
                }
                self._write()
            case _:  # pragma: no cover - mypy proves every event is matched
                assert_never(event)

    def _steps(self) -> list[dict[str, Any]]:
        steps: list[dict[str, Any]] = self._record[RecordKey.STEPS]
        return steps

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
