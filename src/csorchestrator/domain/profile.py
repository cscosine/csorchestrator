"""Profiles: named selections of steps and actions (B15). ``all`` is the standard workflow."""

import dataclasses
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Action, Step

_TAG_PREFIX = "tag:"
_NAME = r"[A-Za-z0-9][A-Za-z0-9_.\-/]*"
_ACTION = r"[a-z][a-z0-9\-]*"
_SELECTION = re.compile(
    rf"^(?:(?P<tag>{_TAG_PREFIX}{_NAME})|(?P<step>{_NAME}))(?::(?P<actions>{_ACTION}(?:\+{_ACTION})*))?$"
)


class ProfileCode(StrEnum):
    SELECTION_INVALID = "profile.selection.invalid"
    SELECTION_NOTHING = "profile.selection.nothing"
    ACTION_UNKNOWN = "profile.action.unknown"
    EMPTY = "profile.empty"


class Target(ABC):
    """Which steps a selection is about."""

    @abstractmethod
    def matches(self, step: Step) -> bool: ...

    @abstractmethod
    def describe(self) -> str: ...


@dataclass(frozen=True)
class StepTarget(Target):
    """A step id: the step in every variant."""

    step_id: str

    def matches(self, step: Step) -> bool:
        return step.id == self.step_id

    def describe(self) -> str:
        return repr(self.step_id)


@dataclass(frozen=True)
class TagTarget(Target):
    tag: str

    def matches(self, step: Step) -> bool:
        return self.tag in step.tags

    def describe(self) -> str:
        return f"{_TAG_PREFIX}{self.tag}"


@dataclass(frozen=True)
class AllSteps(Target):
    def matches(self, step: Step) -> bool:
        return True

    def describe(self) -> str:
        return "every step"


class ActionChoice(ABC):
    """Which actions a selection runs on each of its steps."""

    @abstractmethod
    def resolve(self, step: Step) -> Result[tuple[Action, ...]]: ...


@dataclass(frozen=True)
class DefaultAction(ActionChoice):
    def resolve(self, step: Step) -> Result[tuple[Action, ...]]:
        return Result.success((step.default,))


@dataclass(frozen=True)
class NamedActions(ActionChoice):
    names: tuple[str, ...]

    def resolve(self, step: Step) -> Result[tuple[Action, ...]]:
        actions: list[Action] = []
        errors: list[Diagnostic] = []
        for name in self.names:
            action = step.action(name)
            if action is None:
                errors.append(
                    Diagnostic.error(
                        ProfileCode.ACTION_UNKNOWN,
                        f"{step.key.describe()!r} has no action {name!r}",
                        step=step.key,
                        hint="its actions: " + ", ".join(a.name for a in step.actions),
                    )
                )
            else:
                actions.append(action)
        return Result.failure(errors) if errors else Result.success(tuple(actions))


DEFAULT = DefaultAction()


@dataclass(frozen=True, kw_only=True)
class Selection:
    target: Target
    actions: ActionChoice = DEFAULT

    @classmethod
    def parse(cls, text: str) -> Result["Selection"]:
        """``"<step id>"``, ``"<step id>:<action>+<action>"``, ``"tag:<tag>"``, ``"tag:<tag>:<action>"``."""
        match = _SELECTION.match(text.strip())
        if match is None:
            return Result.failure(
                [
                    Diagnostic.error(
                        ProfileCode.SELECTION_INVALID,
                        f"invalid step selection {text!r}",
                        hint='expected "<step id>[:<action>+<action>]" or "tag:<tag>[:<action>]"',
                    )
                ]
            )
        tag, step_id, actions = match.group("tag"), match.group("step"), match.group("actions")
        target: Target = TagTarget(tag.removeprefix(_TAG_PREFIX)) if tag else StepTarget(step_id)
        choice: ActionChoice = NamedActions(tuple(actions.split("+"))) if actions else DEFAULT
        return Result.success(cls(target=target, actions=choice))


@dataclass(frozen=True, kw_only=True)
class Profile:
    """Which steps run and with which actions; the steps not selected are skipped."""

    name: str
    description: str = ""
    selections: tuple[Selection, ...] = ()

    def resolve(self, steps: tuple[Step, ...]) -> Result[dict[StepKey, tuple[Action, ...]]]:
        """The actions of each selected step, in the order of the selections; every problem reported."""
        if not self.selections:
            return Result.failure(
                [
                    Diagnostic.error(
                        ProfileCode.EMPTY,
                        f"profile {self.name!r} selects nothing",
                        hint="select steps, or use the profile 'all'",
                    )
                ]
            )
        chosen: dict[StepKey, list[Action]] = {}
        errors: list[Diagnostic] = []
        for selection in self.selections:
            matched = [s for s in steps if selection.target.matches(s)]
            if not matched:
                errors.append(
                    Diagnostic.error(
                        ProfileCode.SELECTION_NOTHING,
                        f"profile {self.name!r}: {selection.target.describe()} selects no step",
                    )
                )
            for step in matched:
                resolved = selection.actions.resolve(step)
                errors += [
                    dataclasses.replace(d, message=f"profile {self.name!r}: {d.message}") for d in resolved.errors
                ]
                actions = chosen.setdefault(step.key, [])
                actions += [a for a in resolved.value or () if a not in actions]
        if errors:
            return Result.failure(errors)
        return Result.success({key: tuple(actions) for key, actions in chosen.items()})


ALL = Profile(
    name="all",
    description="every step, its default action: the standard workflow",
    selections=(Selection(target=AllSteps()),),
)
