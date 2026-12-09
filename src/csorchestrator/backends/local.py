"""The local backend: runs the steps on this machine."""

from collections.abc import Callable, Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import assert_never

from csorchestrator.backends.backend import Backend, BackendRun, Handlers, RunInfo, StepContext
from csorchestrator.backends.local_delete import delete_claimed
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Action, Step
from csorchestrator.foundation.process import Exited, Stopped, run_process


class LocalCode(StrEnum):
    PROCESS_START = "process.start"
    PROCESS_FOLDER = "process.folder"
    PROCESS_EXIT = "process.exit"
    PROCESS_INTERRUPTED = "process.interrupted"


class LocalRun(BackendRun["LocalContext"]):
    """The state of one local run, shared by its steps across every variant (filled by the step kinds of S1-S3)."""

    def __init__(self, info: RunInfo) -> None:
        self.info = info

    def context(self, step: Step, action: Action, configurations: tuple[Configuration, ...] = ()) -> "LocalContext":
        return LocalContext(info=self.info, step=step, action=action, configurations=configurations, run_state=self)


class LocalContext(StepContext):
    def __init__(
        self,
        *,
        info: RunInfo,
        step: Step,
        action: Action,
        configurations: tuple[Configuration, ...] = (),
        run_state: LocalRun,
    ) -> None:
        super().__init__(info=info, step=step, action=action, configurations=configurations)
        self.run_state = run_state

    def run(
        self, command: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> Result[None]:
        """Run a command (no stdin), its output as ``StepOutput`` events.

        Not ok when the command cannot start, exits non-zero, or is stopped (``process.interrupted``: the handler
        must not record its work as done; the executor reports the step as interrupted, not failed).
        """
        folder = cwd or self.info.workspace
        if not folder.is_dir():  # else the OS blames the command (ENOENT names the executable)
            return self._error(LocalCode.PROCESS_FOLDER, f"cannot run {command[0]!r} in {folder}: no such folder")
        try:
            outcome = run_process(command, self.output, self.info.token, cwd=folder, env=env)
        except OSError as e:
            return self._error(LocalCode.PROCESS_START, f"cannot run {command[0]!r}: {e}")
        match outcome:
            case Stopped():
                return self._error(LocalCode.PROCESS_INTERRUPTED, f"{command[0]!r} stopped on request")
            case Exited(code=0):
                return Result.success(None)
            case Exited(code=code):
                return self._error(LocalCode.PROCESS_EXIT, f"{command[0]!r} exited with code {code}")
            case _:  # pragma: no cover - every outcome is matched above
                assert_never(outcome)

    def _error(self, code: LocalCode, message: str) -> Result[None]:
        return Result.failure([Diagnostic.error(code, message, step=self.step.key)])


class LocalBackend(Backend[LocalContext]):
    def __init__(self, name: str = "local", handlers: Handlers[LocalContext] | None = None) -> None:
        super().__init__(name, handlers)

    def handler_for(self, step: Step) -> Callable[[Step, LocalContext], Result[None]] | None:
        """The kind's handler; the deletes are the backend's, for every kind (``Step.deleted_by``: some of its
        claims)."""
        handler = super().handler_for(step)
        if handler is None:
            return None

        def run(step: Step, context: LocalContext) -> Result[None]:
            deleted = step.deleted_by(context.action, context.configurations)
            return handler(step, context) if deleted is None else delete_claimed(step, deleted, context)

        return run

    def begin(self, info: RunInfo) -> LocalRun:
        return LocalRun(info)
