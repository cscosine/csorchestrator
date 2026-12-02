"""Steps: data only (B1). A kind of step subclasses ``Step`` with its own fields; backends hold the handlers."""

from dataclasses import dataclass, field

from csorchestrator.domain.effects import Effect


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
    """One unit of work. ``needs``: the ids of the steps it depends on, declared before it in the recipe.

    Nothing is checked here: ``make_plan`` validates the steps and reports every problem as a diagnostic.
    """

    id: str
    title: str = ""
    tags: frozenset[str] = frozenset()
    needs: tuple[str, ...] = ()
    default: Action = DEFAULT_ACTION
    extras: tuple[Action, ...] = field(default=())

    @property
    def actions(self) -> tuple[Action, ...]:
        """The default action first, then the extras."""
        return (self.default, *self.extras)

    def action(self, name: str) -> Action | None:
        return next((a for a in self.actions if a.name == name), None)

    @property
    def label(self) -> str:
        return self.title or self.id
