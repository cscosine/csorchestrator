"""Steps: data only (B1). A kind of step subclasses ``Step`` with its own fields; backends hold the handlers."""

from dataclasses import dataclass, field

from csorchestrator.domain.claims import Claim
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.scope import COMMON, Scope


@dataclass(frozen=True, kw_only=True)
class Action:
    """Something a step can do: its default action (the standard workflow) or an extra (B15)."""

    name: str
    description: str = ""
    effects: frozenset[Effect] = frozenset()

    @property
    def destructive(self) -> bool:
        return Effect.DESTRUCTIVE in self.effects


DEFAULT_ACTION = Action(name="run", description="the standard workflow of the step")


@dataclass(frozen=True, kw_only=True)
class Step:
    """One unit of work, identified by its ``key``: its id and its scope (the same id in two variants is two steps).
    ``needs``: the ids of the steps it depends on, declared before it; in its own scope, else a common step.

    Nothing is checked here: ``make_plan`` validates the steps and reports every problem as a diagnostic. A kind of
    step adds its own rules by overriding ``validate``, and says what it writes by overriding ``claims``.
    """

    id: str
    title: str = ""
    tags: frozenset[str] = frozenset()
    needs: tuple[str, ...] = ()
    default: Action = DEFAULT_ACTION
    extras: tuple[Action, ...] = field(default=())
    scope: Scope = COMMON

    @property
    def key(self) -> StepKey:
        return StepKey(self.id, self.scope)

    @property
    def actions(self) -> tuple[Action, ...]:
        """The default action first, then the extras."""
        return (self.default, *self.extras)

    def action(self, name: str) -> Action | None:
        return next((a for a in self.actions if a.name == name), None)

    def validate(self) -> tuple[Diagnostic, ...]:
        """The rules of this kind of step, beyond the generic ones of ``make_plan``; none by default."""
        return ()

    def claims(self) -> tuple[Claim, ...]:
        """What this step writes (B17); none by default."""
        return ()

    @property
    def label(self) -> str:
        return self.title or self.id
