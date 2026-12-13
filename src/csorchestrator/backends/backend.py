"""A backend: the handlers of the step types it supports, the context it gives them, its state across a run (B1).

The backends are csorchestrator's (``local``, ``github``). The executor is the same for every backend: the local one
runs the steps, the GitHub one writes them as workflow fragments (assembled into a workflow in S7). What every handler
gets is ``StepContext``; each backend adds its own (``LocalContext``: run a command; ``GitHubContext``: add a workflow
step). The handlers of a backend are csorchestrator's own for its step kinds, plus those of the project's extensions.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Generic, TypeVar

from csorchestrator.domain.claims import Claim, ClaimTable
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.events import RunEvent, Status, StepOutput, Stream
from csorchestrator.domain.plan import Plan, PlanEntry
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import Scope
from csorchestrator.domain.step import Action, Step
from csorchestrator.foundation.cancel import CancellationToken


class BackendCode(StrEnum):
    HANDLER_MISSING = "backend.handler.missing"
    HANDLER_DUPLICATE = "backend.handler.duplicate"


@dataclass(frozen=True, kw_only=True)
class Places:
    """Where a run happens: the workspace (everything written), the project folder (the project script; ``None``:
    a run without one, e.g. a test)."""

    workspace: Path
    project: Path | None = None


@dataclass(frozen=True, kw_only=True)
class RunInfo:
    """What every step of a run shares, whatever the backend."""

    run_id: str
    plan: Plan
    workspace: Path
    project: Path | None = None
    token: CancellationToken
    publish: Callable[[RunEvent], None]
    claims: ClaimTable


class StepContext:
    """What every handler gets: the step and action, the configurations the action runs on (none for a step
    without configurations; in the step's order), its output, its claims, the stop request (``info.token``)."""

    def __init__(
        self, *, info: RunInfo, step: Step, action: Action, configurations: tuple[Configuration, ...] = ()
    ) -> None:
        self.info = info
        self.step = step
        self.action = action
        self.configurations = configurations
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
    def context(self, step: Step, action: Action, configurations: tuple[Configuration, ...] = ()) -> C: ...

    def finish(self, status: Status) -> Result[None]:
        """The end of the run (e.g. write the workflow); nothing by default."""
        return Result.success(None)


Handler = Callable[[S, C], Result[None]]
Check = Callable[[S, Places], tuple[Diagnostic, ...]]
"""What a backend checks of one selected step before anything runs (a tool missing on this machine)."""


class Handlers(Generic[C]):
    """The handlers of one owner (csorchestrator, an extension) for one backend: ``@handlers.handles(MyStep)``
    registers the handler of a step type; a subclass uses its parent's handler."""

    def __init__(self) -> None:
        self._table: dict[type[Step], Callable[[Step, C], Result[None]]] = {}
        self._checks: dict[type[Step], Callable[[Step, Places], tuple[Diagnostic, ...]]] = {}

    def handles(self, step_type: type[S]) -> Callable[[Handler[S, C]], Handler[S, C]]:
        def register(handler: Handler[S, C]) -> Handler[S, C]:
            self._table[step_type] = handler  # type: ignore[assignment]
            return handler

        return register

    def checks(self, step_type: type[S]) -> Callable[[Check[S]], Check[S]]:
        """``@handlers.checks(MyStep)`` registers what is checked of a selected step of that type before the run."""

        def register(check: Check[S]) -> Check[S]:
            self._checks[step_type] = check  # type: ignore[assignment]
            return check

        return register

    def handler_for(self, step: Step) -> Callable[[Step, C], Result[None]] | None:
        for kind in type(step).__mro__:
            handler = self._table.get(kind)
            if handler is not None:
                return handler
        return None

    def check_for(self, step: Step) -> Callable[[Step, Places], tuple[Diagnostic, ...]] | None:
        for kind in type(step).__mro__:
            check = self._checks.get(kind)
            if check is not None:
                return check
        return None

    @property
    def step_types(self) -> frozenset[type[Step]]:
        return frozenset(self._table)

    @staticmethod
    def combine(backend: str, owners: Sequence[tuple[str, "Handlers[C]"]]) -> "Result[Handlers[C]]":
        """One table from the tables of several owners; a step type handled by two of them is an error."""
        combined: Handlers[C] = Handlers()
        owner_of: dict[type[Step], str] = {}
        problems: list[Diagnostic] = []
        for owner, handlers in owners:
            for step_type, handler in handlers._table.items():
                first = owner_of.setdefault(step_type, owner)
                if first != owner:
                    problems.append(
                        Diagnostic.error(
                            BackendCode.HANDLER_DUPLICATE,
                            f"{step_type.__name__} steps have two handlers in backend {backend!r}: "
                            f"from {first!r} and from {owner!r}",
                        )
                    )
                    continue
                combined._table[step_type] = handler
                if step_type in handlers._checks:
                    combined._checks[step_type] = handlers._checks[step_type]
        return Result.failure(problems) if problems else Result.success(combined)


class Backend(ABC, Generic[C]):
    """A backend and its handlers (``handles`` registers one more)."""

    def __init__(self, name: str, handlers: Handlers[C] | None = None) -> None:
        self.name = name
        self.handlers: Handlers[C] = handlers if handlers is not None else Handlers()

    def handles(self, step_type: type[S]) -> Callable[[Handler[S, C]], Handler[S, C]]:
        return self.handlers.handles(step_type)

    def handler_for(self, step: Step) -> Callable[[Step, C], Result[None]] | None:
        return self.handlers.handler_for(step)

    def preflight(self, plan: Plan, places: Places) -> tuple[Diagnostic, ...]:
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
        return missing or self.check(plan.selected, places)

    def check(self, selected: Sequence[PlanEntry], places: Places) -> tuple[Diagnostic, ...]:
        """What only this backend knows about the selected steps (e.g. a tool missing on this machine): the checks
        of their kinds. Done on the selected steps only: what is not run needs nothing."""
        problems: list[Diagnostic] = []
        for entry in selected:
            check = self.handlers.check_for(entry.step)
            if check is not None:
                problems += check(entry.step, places)
        return tuple(dict.fromkeys(problems))  # the same of several steps: said once

    @abstractmethod
    def begin(self, info: RunInfo) -> BackendRun[C]: ...
