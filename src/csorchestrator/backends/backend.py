"""A backend: the handlers of the step types it supports, the context it gives them, its state across a run (B1).

The executor is the same for every backend: the local one runs the steps, the GitHub one (S7) writes them into a
workflow. What every handler gets is ``StepContext``; each backend adds its own (``LocalContext``: run a command).
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Generic, TypeVar

from csorchestrator.domain.claims import Claim, ClaimTable
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.events import RunEvent, Status, StepOutput, Stream
from csorchestrator.domain.plan import Plan, PlanEntry
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import Scope
from csorchestrator.domain.step import Action, Step
from csorchestrator.foundation.cancel import CancellationToken


class BackendCode(StrEnum):
    HANDLER_MISSING = "backend.handler.missing"


@dataclass(frozen=True, kw_only=True)
class RunInfo:
    """What every step of a run shares, whatever the backend."""

    run_id: str
    plan: Plan
    workspace: Path
    token: CancellationToken
    publish: Callable[[RunEvent], None]
    claims: ClaimTable


class StepContext:
    """What every handler gets: the step and action, its output, its claims, the stop request (``info.token``)."""

    def __init__(self, *, info: RunInfo, step: Step, action: Action) -> None:
        self.info = info
        self.step = step
        self.action = action
        self._claim_problems: list[Diagnostic] = []

    @property
    def scope(self) -> Scope:
        return self.step.scope

    def output(self, line: str, stream: Stream = Stream.STDOUT) -> None:
        self.info.publish(StepOutput(run_id=self.info.run_id, step=self.step.key, line=line, stream=stream))

    def claim(self, claim: Claim) -> Result[None]:
        """Claim what only the run knows (e.g. a folder named by a downloaded manifest), checked at once against
        every claim of the run. A conflict fails the step even if the handler goes on."""
        problems = self.info.claims.add(self.step.key, claim)
        self._claim_problems += problems
        return Result.failure(problems) if problems else Result.success(None)

    @property
    def claim_problems(self) -> tuple[Diagnostic, ...]:
        return tuple(self._claim_problems)


C = TypeVar("C", bound=StepContext)
S = TypeVar("S", bound=Step)


class BackendRun(ABC, Generic[C]):
    """One run in a backend, from ``Backend.begin`` to ``finish``: the state shared by its steps across every
    variant of the matrix (e.g. the workflow being written), and the maker of their contexts."""

    @abstractmethod
    def context(self, step: Step, action: Action) -> C: ...

    def finish(self, status: Status) -> Result[None]:
        """The end of the run (e.g. write the workflow); nothing by default."""
        return Result.success(None)


class Backend(ABC, Generic[C]):
    """``@backend.handles(MyStep)`` registers the handler of a step type; a subclass uses its parent's handler."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._handlers: dict[type[Step], Callable[[Step, C], Result[None]]] = {}

    def handles(self, step_type: type[S]) -> Callable[[Callable[[S, C], Result[None]]], Callable[[S, C], Result[None]]]:
        def register(handler: Callable[[S, C], Result[None]]) -> Callable[[S, C], Result[None]]:
            self._handlers[step_type] = handler  # type: ignore[assignment]
            return handler

        return register

    def handler_for(self, step: Step) -> Callable[[Step, C], Result[None]] | None:
        for kind in type(step).__mro__:
            handler = self._handlers.get(kind)
            if handler is not None:
                return handler
        return None

    def preflight(self, plan: Plan) -> tuple[Diagnostic, ...]:
        """Before anything runs: a handler for every selected step, then what only this backend can check."""
        missing = tuple(
            Diagnostic.error(
                BackendCode.HANDLER_MISSING,
                f"backend {self.name!r} cannot run {type(e.step).__name__} steps",
                step=e.step.key,
            )
            for e in plan.selected
            if self.handler_for(e.step) is None
        )
        return missing or self.check(plan.selected)

    def check(self, selected: Sequence[PlanEntry]) -> tuple[Diagnostic, ...]:
        """What only this backend knows about the selected steps (e.g. a tool missing on this machine); nothing by
        default. Done on the selected steps only: what is not run needs nothing."""
        return ()

    @abstractmethod
    def begin(self, info: RunInfo) -> BackendRun[C]: ...
