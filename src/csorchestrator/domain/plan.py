"""The plan: what a run does, decided before it starts (the steps validated, the profile applied)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.profile import Profile, Selection
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Action, Step

_STEP_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-/]*$")
_ACTION_NAME = re.compile(r"^[a-z][a-z0-9\-]*$")


@dataclass(frozen=True, kw_only=True)
class PlanEntry:
    """A step of the recipe: the actions it runs, or why it is skipped."""

    step: Step
    actions: tuple[Action, ...] = ()
    skipped: str | None = None

    @property
    def selected(self) -> bool:
        return self.skipped is None


@dataclass(frozen=True, kw_only=True)
class Plan:
    """Every step of the recipe in its order, selected or skipped by ``profile``."""

    profile: str
    entries: tuple[PlanEntry, ...]

    @property
    def selected(self) -> tuple[PlanEntry, ...]:
        return tuple(e for e in self.entries if e.selected)

    @property
    def effects(self) -> frozenset[Effect]:
        """Every effect of the selected actions: what the pre-flight must allow (B3)."""
        return frozenset(effect for e in self.selected for a in e.actions for effect in a.effects)

    def entry(self, step_id: str) -> PlanEntry | None:
        return next((e for e in self.entries if e.step.id == step_id), None)


def validate_steps(steps: Sequence[Step]) -> list[Diagnostic]:
    """Ids valid and unique; action names valid and unique per step; ``needs`` known and declared before."""
    diagnostics: list[Diagnostic] = []
    seen: set[str] = set()
    for step in steps:
        if not _STEP_ID.match(step.id):
            diagnostics.append(
                Diagnostic.error(
                    "step.id.invalid",
                    f"invalid step id {step.id!r}",
                    step_id=step.id,
                    hint="letters, digits and _ . - /, starting with a letter or a digit",
                )
            )
        if step.id in seen:
            diagnostics.append(
                Diagnostic.error("step.id.duplicate", f"two steps are named {step.id!r}", step_id=step.id)
            )
        names = [a.name for a in step.actions]
        for name in names:
            if not _ACTION_NAME.match(name):
                diagnostics.append(
                    Diagnostic.error(
                        "step.action.invalid",
                        f"invalid action name {name!r}",
                        step_id=step.id,
                        hint="lowercase letters, digits and -, starting with a letter",
                    )
                )
        for name in sorted({n for n in names if names.count(n) > 1}):
            diagnostics.append(
                Diagnostic.error("step.action.duplicate", f"two actions are named {name!r}", step_id=step.id)
            )
        for need in step.needs:
            if need not in seen:
                known = any(s.id == need for s in steps)
                diagnostics.append(
                    Diagnostic.error(
                        "step.needs.order" if known else "step.needs.unknown",
                        f"{step.id!r} needs {need!r}, "
                        + ("declared after it" if known else "which is not a step of the recipe"),
                        step_id=step.id,
                    )
                )
        seen.add(step.id)
    return diagnostics


def _matches(selection: Selection, step: Step) -> bool:
    tag = selection.tag
    return tag in step.tags if tag is not None else step.id == selection.target


def make_plan(steps: Sequence[Step], profile: Profile) -> Result[Plan]:
    """Validate the steps, apply the profile; every problem is a diagnostic, all of them reported at once."""
    diagnostics = validate_steps(steps)
    if diagnostics:
        return Result.failure(diagnostics)

    chosen: dict[str, list[Action]] = {}
    for selection in profile.selections or (Selection(target=s.id) for s in steps):
        matched = [s for s in steps if _matches(selection, s)]
        if not matched:
            diagnostics.append(
                Diagnostic.error(
                    "profile.selection.nothing",
                    f"profile {profile.name!r}: {selection.target!r} selects no step",
                )
            )
        for step in matched:
            actions = chosen.setdefault(step.id, [])
            for name in selection.actions or (step.default.name,):
                action = step.action(name)
                if action is None:
                    diagnostics.append(
                        Diagnostic.error(
                            "profile.action.unknown",
                            f"profile {profile.name!r}: {step.id!r} has no action {name!r}",
                            step_id=step.id,
                            hint="its actions: " + ", ".join(a.name for a in step.actions),
                        )
                    )
                elif action not in actions:
                    actions.append(action)
    if diagnostics:
        return Result.failure(diagnostics)

    entries = tuple(
        PlanEntry(step=s, actions=tuple(chosen[s.id]))
        if s.id in chosen
        else PlanEntry(step=s, skipped=f"not in profile {profile.name!r}")
        for s in steps
    )
    warnings = [
        Diagnostic.warning(
            "plan.needs.skipped",
            f"{step.id!r} needs {need!r}, skipped by profile {profile.name!r}: its outputs must already be there",
            step_id=step.id,
            hint=f"add {need!r} to the profile if they are not",
        )
        for step in steps
        if step.id in chosen
        for need in step.needs
        if need not in chosen
    ]
    return Result.success(Plan(profile=profile.name, entries=entries), warnings)
