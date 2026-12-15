"""The history of the runs: the run folders of a workspace, read back for display, pruned, cleaned (B17: never read
to decide what runs)."""

import json
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.result import Result
from csorchestrator.engine.run_record import FROM_RECIPE, RECORD, RUNS, RecordKey, RunState, StepOutcome

KEEP = 50  # the runs kept by the automatic pruning


class HistoryCode(StrEnum):
    NO_RUNS = "history.none"
    RUN_UNKNOWN = "history.run.unknown"
    RUN_AMBIGUOUS = "history.run.ambiguous"
    RECORD_UNREADABLE = "history.record.unreadable"


@dataclass(frozen=True, kw_only=True)
class RecordedDiagnostic:
    """A diagnostic as recorded: its code is the recorded text (display only)."""

    level: Level
    code: str
    message: str
    hint: str | None


@dataclass(frozen=True)
class RecordedSetting:
    """A value a run used: its name, its value, where it came from (``FROM_RECIPE``, ``profile mine``, …)."""

    name: str
    value: str
    origin: str


@dataclass(frozen=True, kw_only=True)
class RecordedStep:
    number: int  # the step's position in the plan
    action_number: int | None  # the action's position in the step; none for a skipped or reused step
    label: str
    step_id: str
    variant: str | None  # none for a common step
    outcome: StepOutcome
    action: str | None  # none for a skipped or reused step
    configurations: tuple[str, ...] = ()  # what the action ran on; none for a step without configurations
    duration_s: float | None
    reason: str | None  # why it was skipped
    by: str | None  # the step that did its work
    diagnostics: tuple[RecordedDiagnostic, ...]
    log: Path | None  # absolute; none when the action wrote nothing


@dataclass(frozen=True, kw_only=True)
class RecordedRun:
    run_id: str
    project: str | None = None  # the recipe's name
    version: str | None = None  # the version it releases
    folder: Path
    profile: str
    started: str
    state: RunState
    duration_s: float | None
    steps: tuple[RecordedStep, ...]
    notices: tuple[RecordedDiagnostic, ...]
    diagnostics: tuple[RecordedDiagnostic, ...]
    settings: Mapping[str, tuple[RecordedSetting, ...]] = field(default_factory=dict)
    """Per step label: the values the run used (``Step.settings``) and where each came from."""


def _settings(items: list[dict[str, Any]]) -> dict[str, tuple[RecordedSetting, ...]]:
    return {
        item[RecordKey.STEP][RecordKey.LABEL]: tuple(
            RecordedSetting(v[RecordKey.NAME], v[RecordKey.VALUE], v.get(RecordKey.FROM, FROM_RECIPE))
            for v in item[RecordKey.VALUES]
        )
        for item in items
    }


def _diagnostics(items: list[dict[str, Any]]) -> tuple[RecordedDiagnostic, ...]:
    return tuple(
        RecordedDiagnostic(
            level=Level(d[RecordKey.LEVEL]),
            code=d[RecordKey.CODE],
            message=d[RecordKey.MESSAGE],
            hint=d.get(RecordKey.HINT),
        )
        for d in items
    )


def _run(folder: Path, data: dict[str, Any]) -> RecordedRun:
    steps = tuple(
        RecordedStep(
            number=s[RecordKey.NUMBER],
            action_number=s.get(RecordKey.ACTION_NUMBER),
            label=s[RecordKey.STEP][RecordKey.LABEL],
            step_id=s[RecordKey.STEP].get(RecordKey.ID, s[RecordKey.STEP][RecordKey.LABEL]),
            variant=s[RecordKey.STEP].get(RecordKey.VARIANT),
            outcome=StepOutcome(s[RecordKey.STATUS]),
            action=s.get(RecordKey.ACTION),
            configurations=tuple(s.get(RecordKey.CONFIGURATIONS, ())),
            duration_s=s.get(RecordKey.DURATION),
            reason=s.get(RecordKey.REASON),
            by=s[RecordKey.BY][RecordKey.LABEL] if RecordKey.BY in s else None,
            diagnostics=_diagnostics(s.get(RecordKey.DIAGNOSTICS, [])),
            log=folder / s[RecordKey.LOG] if s.get(RecordKey.LOG) else None,
        )
        for s in data[RecordKey.STEPS]
    )
    return RecordedRun(
        run_id=data[RecordKey.RUN_ID],
        project=data.get(RecordKey.PROJECT),
        version=data.get(RecordKey.VERSION),
        folder=folder,
        profile=data[RecordKey.PROFILE],
        started=data[RecordKey.STARTED],
        state=RunState(data[RecordKey.STATE]),
        duration_s=data.get(RecordKey.DURATION),
        steps=steps,
        notices=_diagnostics(data.get(RecordKey.NOTICES, [])),
        diagnostics=_diagnostics(data.get(RecordKey.DIAGNOSTICS, [])),
        settings=_settings(data.get(RecordKey.SETTINGS, [])),
    )


class RunHistory:
    def __init__(self, workspace: Path) -> None:
        self.root = workspace / RUNS

    def _folders(self) -> list[Path]:
        """Newest first: a run id starts with its UTC time."""
        if not self.root.is_dir():
            return []
        return sorted((p for p in self.root.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)

    def read(self, folder: Path) -> Result[RecordedRun]:
        try:
            data = json.loads((folder / RECORD).read_text(encoding="utf-8"))
            return Result.success(_run(folder, data))
        except (OSError, ValueError, KeyError, TypeError) as e:
            return Result.failure(
                [
                    Diagnostic.error(
                        HistoryCode.RECORD_UNREADABLE,
                        f"the record of run {folder.name} cannot be read: {type(e).__name__}: {e}",
                        hint="runs clean deletes the history",
                    )
                ]
            )

    def runs(self) -> Result[tuple[RecordedRun, ...]]:
        """Every run, newest first; an unreadable record is a warning, the others are still listed."""
        runs: list[RecordedRun] = []
        warnings: list[Diagnostic] = []
        for folder in self._folders():
            read = self.read(folder)
            if read.value is not None:
                runs.append(read.value)
            warnings += [Diagnostic.warning(d.code, d.message, hint=d.hint) for d in read.errors]
        return Result.success(tuple(runs), warnings)

    def find(self, run_id: str | None) -> Result[RecordedRun]:
        """A run by its id or a unique start of it; the last run without one."""
        folders = self._folders()
        if not folders:
            return Result.failure([Diagnostic.error(HistoryCode.NO_RUNS, f"no run in {self.root}")])
        if run_id is None:
            return self.read(folders[0])
        matches = [f for f in folders if f.name.startswith(run_id)]
        if len(matches) == 1:
            return self.read(matches[0])
        code = HistoryCode.RUN_AMBIGUOUS if matches else HistoryCode.RUN_UNKNOWN
        found = ", ".join(f.name for f in matches) if matches else "none"
        return Result.failure([Diagnostic.error(code, f"run {run_id!r}: matches {found}", hint="runs lists them")])

    def prune(self, keep: int = KEEP) -> int:
        """Delete all but the newest ``keep`` runs; how many were deleted."""
        old = self._folders()[keep:]
        for folder in old:
            shutil.rmtree(folder, ignore_errors=True)
        return len(old)

    def clean(self) -> int:
        """Delete every run; how many were deleted."""
        return self.prune(keep=0)
