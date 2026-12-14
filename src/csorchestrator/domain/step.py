"""Steps: data only (B1). A kind of step subclasses ``Step`` with its own fields; backends hold the handlers."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import ClassVar

from csorchestrator.domain.claims import Claim
from csorchestrator.domain.configuration import Configuration, describe_configurations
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


@dataclass(frozen=True)
class ActionRun:
    """An action as a run does it: on these configurations of its step (none for a step without configurations),
    in the step's order."""

    action: Action
    configurations: tuple[Configuration, ...] = ()

    def describe(self) -> str:
        """``build`` or ``build (debug, release)``."""
        if not self.configurations:
            return self.action.name
        return f"{self.action.name} ({describe_configurations(self.configurations)})"


DEFAULT_ACTION = Action(name="run", description="the standard workflow of the step")

DELETE = Action(
    name="delete",
    description="delete what the step wrote in the workspace (its claims); the next run makes it again",
    effects=frozenset({Effect.DESTRUCTIVE}),
)
"""An extra any kind of step may offer: the local backend does it for every kind, from the step's claims."""


@dataclass(frozen=True)
class Installed:
    """What a build installs: its install folder in the workspace and the configurations it builds there."""

    folder: PurePosixPath
    configurations: tuple[Configuration, ...]


@dataclass(frozen=True)
class Deploys:
    """Where a build says what deployments it makes: its build folder in the workspace (the one of every
    configuration, or the folder of theirs) and its configurations."""

    folder: PurePosixPath
    configurations: tuple[Configuration, ...]


@dataclass(frozen=True, kw_only=True)
class Step:
    """One unit of work, identified by its ``key``: its id and its scope (the same id in two variants is two steps).
    ``needs``: the ids of the steps it depends on, anywhere in the recipe; in its own scope, else a common step (a
    common step needing an id of the variants' steps only: every one of them). The
    steps run in the order of these needs (``plan.run_order``: the recipe's wherever they allow it; a cycle is an
    error). ``group``: shown together with the steps of the same group just before or after it (a group never changes
    the order); a profile can select a group as a tag.

    Nothing is checked here: ``make_plan`` validates the steps and reports every problem as a diagnostic. A kind of
    step adds its own rules by overriding ``validate``, and says what it writes by overriding ``claims``.
    """

    id: str
    title: str = ""
    tags: frozenset[str] = frozenset()
    group: str | None = None
    needs: tuple[str, ...] = ()
    default: Action = DEFAULT_ACTION
    extras: tuple[Action, ...] = field(default=())
    scope: Scope = COMMON

    actions_in_order: ClassVar[bool] = False
    """A kind whose actions run in the order it declares them (``actions``), whatever the order a profile names them
    in (e.g. a build: configure, build, install, test)."""

    in_graph: ClassVar[bool] = True
    """A kind drawn in the graph of the recipe (a variant's release record, which needs every package, is not)."""

    on_request: ClassVar[bool] = False
    """A kind a developer's run does only when a profile names it (its id, tag or group), not for "every step"
    (``all``); a generated workflow always has it (the quality checks)."""

    concurrent: ClassVar[bool] = False
    """A kind whose steps may run at the same time as each other (e.g. checkouts): the executor runs consecutive
    steps of such kinds, with no ``needs`` between them, in a bounded pool."""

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

    def validate_against(self, steps: Sequence["Step"]) -> tuple[Diagnostic, ...]:
        """The rules of this kind that look at other steps of the recipe (``steps``: all of them, as chosen); none by
        default."""
        return ()

    def validate_run(self, run: ActionRun) -> tuple[Diagnostic, ...]:
        """The rules of one action on the configurations a profile asks for (the plan calls it for each action
        selected); none by default."""
        return ()

    def claims(self) -> tuple[Claim, ...]:
        """What this step writes (B17); none by default."""
        return ()

    def built_from(self) -> str | None:
        """The id of the step whose output this step builds (a build: its checkout): the graph of the recipe draws
        them as one node, the repository. None by default."""
        return None

    def installed(self) -> Installed | None:
        """What it installs (a build: its install folder; a package is made of it); none by default."""
        return None

    def deploys(self) -> Deploys | None:
        """Where the deployments it makes are said (a csCMake build); none by default."""
        return None

    def deleted_by(self, action: Action, configurations: tuple[Configuration, ...]) -> tuple[Claim, ...] | None:
        """What ``action`` deletes, on these configurations: some of the claims (the local backend deletes them, for
        every kind); ``None``: ``action`` deletes nothing. By default ``delete`` deletes every claim."""
        return self.claims() if action == DELETE else None

    def configurations(self) -> tuple[Configuration, ...]:
        """The build configurations its actions run on, in the order they run (a profile keeps some of them); none
        by default: its actions run once."""
        return ()

    def settings(self) -> tuple[tuple[str, str], ...]:
        """The values a run of it uses, by name, as the run record keeps them (what a run used is read, not guessed);
        none by default."""
        return ()

    @property
    def label(self) -> str:
        return self.title or self.id
