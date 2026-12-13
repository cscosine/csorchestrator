"""Profiles: named selections of steps and actions (B15), and filters of the matrix. ``all`` is the standard
workflow. Built from types, never parsed from a string: a text format (the local TOML file) gives one identifier
per value."""

import dataclasses
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum

from csorchestrator.domain.checkout import CheckoutChoice
from csorchestrator.domain.configuration import EVERY_CONFIGURATION, Configuration, ConfigurationFilter
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.platform import Compiler
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import Scope, Variant
from csorchestrator.domain.step import Action, ActionRun, Step


class ProfileCode(StrEnum):
    SELECTION_NOTHING = "profile.selection.nothing"
    ACTION_UNKNOWN = "profile.action.unknown"
    VARIANT_UNKNOWN = "profile.variant.unknown"
    CONFIGURATION_UNKNOWN = "profile.configuration.unknown"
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
    """Every step, but those of the kinds run on request (``Step.on_request``) unless ``on_request``."""

    on_request: bool = False

    def matches(self, step: Step) -> bool:
        return self.on_request or not step.on_request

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
    """Which variants of the matrix a selection keeps; common steps are always kept (shared by every variant). A
    selection's filters all apply (``Selection.variants``)."""

    def admits(self, scope: Scope) -> bool:
        return all(self.admits_variant(v) for v in scope.variants())  # common: no variant, needed by every one

    @abstractmethod
    def admits_variant(self, variant: Variant) -> bool: ...

    @abstractmethod
    def unknown(self, known: frozenset[Variant]) -> tuple[str, ...]:
        """What it names that no step of the recipe is in: one sentence each (none: all known)."""


@dataclass(frozen=True)
class OnlyVariants(VariantFilter):
    """The variants of these names."""

    names: frozenset[str]

    def admits_variant(self, variant: Variant) -> bool:
        return variant.name in self.names

    def unknown(self, known: frozenset[Variant]) -> tuple[str, ...]:
        names = {v.name for v in known}
        return tuple(f"no step is in variant {n!r}" for n in sorted(self.names - names))


@dataclass(frozen=True)
class OnlyCompilers(VariantFilter):
    """The build variants of these compilers (a variant that is only a name has none)."""

    compilers: frozenset[Compiler]

    def admits_variant(self, variant: Variant) -> bool:
        return variant.platform is not None and variant.platform.compiler in self.compilers

    def unknown(self, known: frozenset[Variant]) -> tuple[str, ...]:
        compilers = {v.platform.compiler for v in known if v.platform is not None}
        missing = sorted(c.value for c in self.compilers - compilers)
        return tuple(f"no step is in a variant of compiler {c!r}" for c in missing)


@dataclass(frozen=True, kw_only=True)
class Selection:
    """Which steps (``target``), what they do (``actions``), in which variants (``variants``: every filter applies;
    none, every variant; common steps are in every one), on which configurations (``configurations``, of the steps
    that have some)."""

    target: Target
    actions: ActionChoice = DEFAULT
    variants: tuple[VariantFilter, ...] = ()
    configurations: ConfigurationFilter = EVERY_CONFIGURATION

    def admits(self, scope: Scope) -> bool:
        return all(f.admits(scope) for f in self.variants)


@dataclass(frozen=True, kw_only=True)
class Profile:
    """Which steps run, with which actions, in which variants, on which configurations; the steps not selected are
    skipped."""

    name: str
    description: str = ""
    selections: tuple[Selection, ...] = ()
    checkouts: tuple[tuple[str, CheckoutChoice], ...] = ()
    """The choices for some checkouts (by step id) in this profile, over the run-wide mode: a mode, a depth."""

    def for_workflow(self) -> "Profile":
        """The same in a generated workflow: where it selects every step, those run on request too."""
        every = AllSteps(on_request=True)
        changed = (dataclasses.replace(s, target=every) if s.target == AllSteps() else s for s in self.selections)
        return dataclasses.replace(self, selections=tuple(changed))

    def resolve(self, steps: tuple[Step, ...]) -> Result[dict[StepKey, tuple[ActionRun, ...]]]:
        """What each selected step runs: its actions, each on the configurations the selections asking for it keep
        (merged: a step selected twice runs each action once, on every configuration asked). Every problem reported
        at once."""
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
        chosen: dict[StepKey, dict[Action, set[Configuration]]] = {}
        order: dict[StepKey, Step] = {}
        for selection in self.selections:
            what = f"profile {self.name!r}: {selection.target.describe()}"
            unknown = [problem for f in selection.variants for problem in f.unknown(known)]
            errors += [
                Diagnostic.error(
                    ProfileCode.VARIANT_UNKNOWN,
                    f"{what}: {problem}",
                    hint="the variants: " + ", ".join(sorted(v.name for v in known)),
                )
                for problem in unknown
            ]
            targeted = [s for s in steps if selection.target.matches(s)]
            in_variants = [s for s in targeted if selection.admits(s.scope)]
            if not targeted:
                errors.append(Diagnostic.error(ProfileCode.SELECTION_NOTHING, f"{what} selects no step"))
            elif not in_variants and not unknown:
                errors.append(
                    Diagnostic.error(ProfileCode.SELECTION_NOTHING, f"{what} is in none of the variants selected")
                )
            have = frozenset(c for s in in_variants for c in s.configurations())
            for missing in sorted(selection.configurations.named() - have):
                errors.append(
                    Diagnostic.error(
                        ProfileCode.CONFIGURATION_UNKNOWN,
                        f"{what}: no step selected has configuration {missing.name!r}",
                        hint=(
                            "their configurations: " + ", ".join(sorted(c.name for c in have))
                            if have
                            else "the steps selected have no configurations"
                        ),
                    )
                )
            for step in in_variants:
                configurations = selection.configurations.choose(step.configurations())
                if step.configurations() and not configurations:
                    continue  # none of its configurations kept: not this selection's
                resolved = selection.actions.resolve(step)
                errors += [
                    dataclasses.replace(d, message=f"profile {self.name!r}: {d.message}") for d in resolved.errors
                ]
                order[step.key] = step
                actions = chosen.setdefault(step.key, {})
                for action in resolved.value or ():
                    actions.setdefault(action, set()).update(configurations)
        if errors:
            return Result.failure(errors)
        return Result.success({key: _runs(order[key], actions) for key, actions in chosen.items()})


def _runs(step: Step, actions: dict[Action, set[Configuration]]) -> tuple[ActionRun, ...]:
    """The runs of ``step``: in the order the profile named its actions, or the step's (``actions_in_order``); each
    on its configurations, in the step's order."""
    named = list(actions)
    if step.actions_in_order:
        declared = list(step.actions)
        named.sort(key=declared.index)
    return tuple(ActionRun(a, tuple(c for c in step.configurations() if c in actions[a])) for a in named)


ALL = Profile(
    name="all",
    description="every step, its default action: the standard workflow",
    selections=(Selection(target=AllSteps()),),
)
