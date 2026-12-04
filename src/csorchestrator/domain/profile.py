"""Profiles: named selections of steps and actions (B15), and filters of the matrix. ``all`` is the standard
workflow. Built from types, never parsed from a string: a text format (the local TOML file) gives one identifier
per value."""

import dataclasses
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum

from csorchestrator.domain.checkout import CheckoutChoice
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import Scope, Variant
from csorchestrator.domain.step import Action, Step


class ProfileCode(StrEnum):
    SELECTION_NOTHING = "profile.selection.nothing"
    ACTION_UNKNOWN = "profile.action.unknown"
    VARIANT_UNKNOWN = "profile.variant.unknown"
    EMPTY = "profile.empty"


class Target(ABC):
    """Which steps a selection is about (in every variant: the variants are the profile's filter)."""

    @abstractmethod
    def matches(self, step: Step) -> bool: ...

    @abstractmethod
    def describe(self) -> str: ...


@dataclass(frozen=True)
class StepTarget(Target):
    step_id: str

    def matches(self, step: Step) -> bool:
        return step.id == self.step_id

    def describe(self) -> str:
        return f"step {self.step_id!r}"


@dataclass(frozen=True)
class KeyTarget(Target):
    """One step in one scope: what a retry or an extra of a single step selects."""

    key: StepKey

    def matches(self, step: Step) -> bool:
        return step.key == self.key

    def describe(self) -> str:
        return f"step {self.key.describe()!r}"


@dataclass(frozen=True)
class TagTarget(Target):
    tag: str

    def matches(self, step: Step) -> bool:
        return self.tag in step.tags

    def describe(self) -> str:
        return f"tag {self.tag!r}"


@dataclass(frozen=True)
class GroupTarget(Target):
    group: str

    def matches(self, step: Step) -> bool:
        return step.group == self.group

    def describe(self) -> str:
        return f"group {self.group!r}"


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


class VariantFilter(ABC):
    """Which variants of the matrix a selection keeps; common steps are always kept (shared by every variant)."""

    @abstractmethod
    def admits(self, scope: Scope) -> bool: ...

    @abstractmethod
    def named(self) -> frozenset[Variant]:
        """The variants it names: each must be a variant of the recipe."""


@dataclass(frozen=True)
class AllVariants(VariantFilter):
    def admits(self, scope: Scope) -> bool:
        return True

    def named(self) -> frozenset[Variant]:
        return frozenset()


@dataclass(frozen=True)
class OnlyVariants(VariantFilter):
    variants: frozenset[Variant]

    def admits(self, scope: Scope) -> bool:
        return scope.admitted_by(self.variants)

    def named(self) -> frozenset[Variant]:
        return self.variants


EVERY_VARIANT = AllVariants()


@dataclass(frozen=True, kw_only=True)
class Selection:
    """Which steps (``target``), what they do (``actions``), in which variants (``variants``; common steps are in
    every one)."""

    target: Target
    actions: ActionChoice = DEFAULT
    variants: VariantFilter = EVERY_VARIANT


@dataclass(frozen=True, kw_only=True)
class Profile:
    """Which steps run, with which actions, in which variants; the steps not selected are skipped."""

    name: str
    description: str = ""
    selections: tuple[Selection, ...] = ()
    checkouts: tuple[tuple[str, CheckoutChoice], ...] = ()
    """The choices for some checkouts (by step id) in this profile, over the run-wide mode: a mode, a depth."""

    def resolve(self, steps: tuple[Step, ...]) -> Result[dict[StepKey, tuple[Action, ...]]]:
        """Every problem reported at once."""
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
        errors: list[Diagnostic] = []
        known = frozenset(v for s in steps for v in s.scope.variants())
        chosen: dict[StepKey, list[Action]] = {}
        for selection in self.selections:
            unknown = selection.variants.named() - known
            for variant in sorted(unknown, key=lambda v: v.name):
                errors.append(
                    Diagnostic.error(
                        ProfileCode.VARIANT_UNKNOWN,
                        f"profile {self.name!r}: {selection.target.describe()}: no step is in variant {variant.name!r}",
                        hint="the variants: " + ", ".join(sorted(v.name for v in known)),
                    )
                )
            targeted = [s for s in steps if selection.target.matches(s)]
            matched = [s for s in targeted if selection.variants.admits(s.scope)]
            if not targeted:
                errors.append(
                    Diagnostic.error(
                        ProfileCode.SELECTION_NOTHING,
                        f"profile {self.name!r}: {selection.target.describe()} selects no step",
                    )
                )
            elif not matched and not unknown:
                errors.append(
                    Diagnostic.error(
                        ProfileCode.SELECTION_NOTHING,
                        f"profile {self.name!r}: {selection.target.describe()} is in none of the variants selected",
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
