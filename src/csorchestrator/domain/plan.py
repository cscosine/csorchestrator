"""The plan: what a run does, decided before it starts.

``make_plan`` validates the whole recipe, like a compiler, whatever the profile selects: each step's generic rules
and its own (``Step.validate``), the claims of every step against each other, the graph of ``needs`` (a cycle is an
error), and the plan rules (any check across steps, given by the layers above). Then it puts the steps in the order
of the graph (``run_order``), applies the profile, and steps doing the same work are done once.
"""

import functools
import heapq
import re
from collections.abc import Callable, Collection, Container, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import TypeVar

from csorchestrator.domain.claims import Claim, ClaimTable
from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.profile import Profile
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import COMMON, Scope, Variant
from csorchestrator.domain.step import Action, ActionRun, Step

_STEP_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-/]*$")
_ACTION_NAME = re.compile(r"^[a-z][a-z0-9\-]*$")
_TAG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")
_NAME_HINT = "letters, digits and _ . -, starting with a letter or a digit"
"""What ``_TAG`` admits: tags, groups, configurations."""

T = TypeVar("T")

PlanRule = Callable[[Sequence[Step]], Iterable[Diagnostic]]
"""A check across the steps of a recipe (e.g. "every build has the checkout of its repository")."""


class PlanCode(StrEnum):
    STEP_ID_INVALID = "step.id.invalid"
    STEP_ID_DUPLICATE = "step.id.duplicate"
    STEP_ACTION_INVALID = "step.action.invalid"
    STEP_TAG_INVALID = "step.tag.invalid"
    STEP_GROUP_INVALID = "step.group.invalid"
    STEP_CONFIGURATION_INVALID = "step.configuration.invalid"
    STEP_CONFIGURATION_DUPLICATE = "step.configuration.duplicate"
    STEP_CONFIGURATIONS_CRASHED = "step.configurations.crashed"
    STEP_ACTION_DUPLICATE = "step.action.duplicate"
    STEP_NEEDS_UNKNOWN = "step.needs.unknown"
    NEEDS_CYCLE = "plan.needs.cycle"
    STEP_VALIDATE_CRASHED = "step.validate.crashed"
    STEP_CLAIMS_CRASHED = "step.claims.crashed"
    STEP_VALIDATE_AGAINST_CRASHED = "step.validate-against.crashed"
    STEP_VALIDATE_RUN_CRASHED = "step.validate-run.crashed"
    RULE_CRASHED = "plan.rule.crashed"
    NEEDS_SKIPPED = "plan.needs.skipped"


class SkipReason(Enum):
    NOT_IN_PROFILE = "not-in-profile"
    EARLIER_FAILURE = "earlier-failure"
    STOPPED = "stopped"
    NOT_HERE = "not-here"
    """Its variant does not run on this host (``domain.host``)."""
    NOT_CHOSEN = "not-chosen"
    """Its variant is not one the developer chose for this run."""
    OFF_BY_DEFAULT = "off-by-default"
    """Its variant runs on this host only when chosen (``domain.host.OffByDefault``)."""

    def describe(self) -> str:
        return {
            SkipReason.NOT_IN_PROFILE: "not in the profile",
            SkipReason.NOT_HERE: "its variant does not run on this host",
            SkipReason.NOT_CHOSEN: "its variant is not chosen",
            SkipReason.OFF_BY_DEFAULT: "its variant is off by default on this host (one made for this machine runs)",
            SkipReason.EARLIER_FAILURE: "an earlier step failed",
            SkipReason.STOPPED: "the run was stopped",
        }[self]


@dataclass(frozen=True)
class Selected:
    """Runs these actions, in this order, each on its configurations."""

    runs: tuple[ActionRun, ...]

    @property
    def actions(self) -> tuple[Action, ...]:
        return tuple(r.action for r in self.runs)

    def describe(self) -> str:
        return "runs: " + ", ".join(r.describe() for r in self.runs)


@dataclass(frozen=True)
class Skipped:
    reason: SkipReason

    def describe(self) -> str:
        return self.reason.describe()


@dataclass(frozen=True)
class Reused:
    """The same work as an earlier selected step (same kind, same claims, same actions): done once, by ``by``."""

    by: StepKey

    def describe(self) -> str:
        return f"done by {self.by.describe()!r}"


Decision = Selected | Skipped | Reused
"""What the plan does with a step: a closed set, matched exhaustively (``assert_never``)."""


@dataclass(frozen=True, kw_only=True)
class PlanEntry:
    step: Step
    decision: Decision

    @property
    def actions(self) -> tuple[Action, ...]:
        return self.decision.actions if isinstance(self.decision, Selected) else ()

    @property
    def runs(self) -> tuple[ActionRun, ...]:
        return self.decision.runs if isinstance(self.decision, Selected) else ()


@dataclass(frozen=True, kw_only=True)
class Plan:
    """Every step of the recipe in the order it runs (``run_order``), with what the profile decided for it."""

    profile: Profile
    entries: tuple[PlanEntry, ...]

    @property
    def selected(self) -> tuple[PlanEntry, ...]:
        return tuple(e for e in self.entries if isinstance(e.decision, Selected))

    @property
    def effects(self) -> frozenset[Effect]:
        """Every effect of the selected actions: what the pre-flight must allow (B3)."""
        return frozenset(effect for e in self.selected for a in e.actions for effect in a.effects)

    def entry(self, key: StepKey) -> PlanEntry | None:
        return next((e for e in self.entries if e.step.key == key), None)


def _guarded(call: Callable[[], T], code: PlanCode, what: str, step: StepKey | None) -> Result[T]:
    """The guard of code given by a kind of step or a rule (B19): an exception is a diagnostic. The domain writes no
    bug report; the message names the culprit."""
    try:
        return Result.success(call())
    except Exception as e:
        return Result.failure(
            [Diagnostic.error(code, f"{what} raised {type(e).__name__}: {e}", step=step, hint="a bug in it")]
        )


def resolve_need(need: str, scope: Scope, keys: Container[StepKey]) -> StepKey | None:
    """The step a ``needs`` entry names: the one of that id in the same scope, else the common one. ``keys``: a set
    or a mapping (a recipe has hundreds of steps, each with its needs)."""
    return next((k for k in (StepKey(need, scope), StepKey(need, COMMON)) if k in keys), None)


def resolve_needs(need: str, scope: Scope, keys: Collection[StepKey]) -> tuple[StepKey, ...]:
    """The steps a ``needs`` entry names: ``resolve_need``'s; for a common step, an id of steps of the variants only:
    every one of them (a release after every variant's part). None: a need of no step."""
    found = resolve_need(need, scope, keys)
    if found is not None:
        return (found,)
    if scope != COMMON:
        return ()
    return tuple(k for k in keys if k.id == need)


def needed(step: Step, keys: Collection[StepKey]) -> tuple[StepKey, ...]:
    """The steps ``step`` needs, among ``keys`` (a set or a mapping; a need of no step left out: the validation
    reports it)."""
    return tuple(dict.fromkeys(k for need in step.needs for k in resolve_needs(need, step.scope, keys)))


def run_order(steps: Sequence[Step]) -> Result[tuple[Step, ...]]:
    """The steps in an order where each comes after the steps it needs: the recipe's order wherever the graph allows
    it (a recipe already in order is kept as it is). A cycle of ``needs`` is an error naming its steps."""
    keys = [s.key for s in steps]
    index = {key: i for i, key in enumerate(keys)}
    needs = {s.key: needed(s, index) for s in steps}
    waiting = {key: len(needs[key]) for key in keys}
    dependents: dict[StepKey, list[StepKey]] = {key: [] for key in keys}
    for key, before in needs.items():
        for need in before:
            dependents[need].append(key)
    ready = [index[k] for k in keys if waiting[k] == 0]
    heapq.heapify(ready)
    ordered: list[Step] = []
    while ready:
        step = steps[heapq.heappop(ready)]
        ordered.append(step)
        for dependent in dependents[step.key]:
            waiting[dependent] -= 1
            if waiting[dependent] == 0:
                heapq.heappush(ready, index[dependent])
    if len(ordered) == len(steps):
        return Result.success(tuple(ordered))
    cycle = _a_cycle({k: needs[k] for k in keys if waiting[k] > 0})
    names = " needs ".join(repr(k.describe()) for k in (*cycle, cycle[0]))
    return Result.failure(
        [
            Diagnostic.error(
                PlanCode.NEEDS_CYCLE,
                f"a cycle of needs: {names}",
                step=cycle[0],
                hint="a step cannot need, even through others, a step that needs it",
            )
        ]
    )


def _a_cycle(left: dict[StepKey, tuple[StepKey, ...]]) -> tuple[StepKey, ...]:
    """One cycle among ``left``, the steps the order could not place: each needs another of them."""
    path: list[StepKey] = []
    key = next(iter(left))
    while key not in path:
        path.append(key)
        key = next(k for k in left[key] if k in left)
    return tuple(path[path.index(key) :])


def _generic_rules(step: Step, seen: set[StepKey], steps: Sequence[Step], keys: frozenset[StepKey]) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    if not _STEP_ID.match(step.id):
        diagnostics.append(
            Diagnostic.error(
                PlanCode.STEP_ID_INVALID,
                f"invalid step id {step.id!r}",
                step=step.key,
                hint="letters, digits and _ . - /, starting with a letter or a digit",
            )
        )
    if step.key in seen:
        diagnostics.append(
            Diagnostic.error(PlanCode.STEP_ID_DUPLICATE, f"two steps are {step.key.describe()!r}", step=step.key)
        )
    for tag in sorted(t for t in step.tags if not _TAG.match(t)):
        diagnostics.append(
            Diagnostic.error(
                PlanCode.STEP_TAG_INVALID,
                f"invalid tag {tag!r}",
                step=step.key,
                hint=_NAME_HINT,
            )
        )
    if step.group is not None and not _TAG.match(step.group):
        diagnostics.append(
            Diagnostic.error(
                PlanCode.STEP_GROUP_INVALID,
                f"invalid group {step.group!r}",
                step=step.key,
                hint=_NAME_HINT,
            )
        )
    configured = _guarded(
        step.configurations,
        PlanCode.STEP_CONFIGURATIONS_CRASHED,
        f"the configurations of {type(step).__qualname__}",
        step.key,
    )
    diagnostics += configured.diagnostics
    configurations = [c.name for c in configured.value or ()]
    for name in configurations:
        if not _TAG.match(name):
            diagnostics.append(
                Diagnostic.error(
                    PlanCode.STEP_CONFIGURATION_INVALID,
                    f"invalid configuration name {name!r}",
                    step=step.key,
                    hint=_NAME_HINT,
                )
            )
    for name in sorted({n for n in configurations if configurations.count(n) > 1}):
        diagnostics.append(
            Diagnostic.error(
                PlanCode.STEP_CONFIGURATION_DUPLICATE, f"two configurations are named {name!r}", step=step.key
            )
        )
    names = [a.name for a in step.actions]
    for name in names:
        if not _ACTION_NAME.match(name):
            diagnostics.append(
                Diagnostic.error(
                    PlanCode.STEP_ACTION_INVALID,
                    f"invalid action name {name!r}",
                    step=step.key,
                    hint="lowercase letters, digits and -, starting with a letter",
                )
            )
    for name in sorted({n for n in names if names.count(n) > 1}):
        diagnostics.append(
            Diagnostic.error(PlanCode.STEP_ACTION_DUPLICATE, f"two actions are named {name!r}", step=step.key)
        )
    for need in step.needs:
        if not resolve_needs(need, step.scope, keys):
            diagnostics.append(
                Diagnostic.error(
                    PlanCode.STEP_NEEDS_UNKNOWN,
                    f"{step.key.describe()!r} needs {need!r}, which is not a step of the recipe"
                    + (" in its scope or a common one" if any(s.id == need for s in steps) else ""),
                    step=step.key,
                )
            )
    return diagnostics


def _apply(rule: PlanRule, steps: Sequence[Step]) -> list[Diagnostic]:
    name = getattr(rule, "__qualname__", repr(rule))
    checked = _guarded(lambda: tuple(rule(steps)), PlanCode.RULE_CRASHED, f"the plan rule {name}", None)
    return [*checked.diagnostics, *(checked.value or ())]


def validate(steps: Sequence[Step], rules: Sequence[PlanRule] = ()) -> Result[dict[StepKey, tuple[Claim, ...]]]:
    """Every rule on every step, every problem reported; the claims of each step when there is no error."""
    diagnostics: list[Diagnostic] = []
    claims: dict[StepKey, tuple[Claim, ...]] = {}
    table = ClaimTable()
    seen: set[StepKey] = set()
    keys = frozenset(s.key for s in steps)
    for step in steps:
        diagnostics += _generic_rules(step, seen, steps, keys)
        kind = type(step).__qualname__
        own = _guarded(step.validate, PlanCode.STEP_VALIDATE_CRASHED, f"the validation of {kind}", step.key)
        diagnostics += [*own.diagnostics, *(own.value or ())]
        across = _guarded(
            functools.partial(step.validate_against, steps),
            PlanCode.STEP_VALIDATE_AGAINST_CRASHED,
            f"the validation of {kind} against the recipe",
            step.key,
        )
        diagnostics += [*across.diagnostics, *(across.value or ())]
        claimed = _guarded(step.claims, PlanCode.STEP_CLAIMS_CRASHED, f"the claims of {kind}", step.key)
        diagnostics += claimed.diagnostics
        claims[step.key] = claimed.value or ()
        for claim in claims[step.key]:
            diagnostics += table.add(step.key, claim)
        seen.add(step.key)
    if not any(d.code in (PlanCode.STEP_NEEDS_UNKNOWN, PlanCode.STEP_ID_DUPLICATE) for d in diagnostics):
        diagnostics += run_order(steps).diagnostics
    for rule in rules:
        diagnostics += _apply(rule, steps)
    if any(d.level is Level.ERROR for d in diagnostics):
        return Result.failure(diagnostics)
    return Result.success(claims, diagnostics)


def make_plan(
    steps: Sequence[Step],
    profile: Profile,
    rules: Sequence[PlanRule] = (),
    *,
    off: Mapping[Variant, SkipReason] | None = None,
) -> Result[Plan]:
    """Validate the whole recipe, apply the profile; every problem is a diagnostic, all of them reported at once.
    ``off``: the variants this run leaves out, each with why (not on this host, not chosen): their steps are
    skipped, whatever the profile selects; the recipe is validated whole."""
    validated = validate(steps, rules)
    if validated.value is None:
        return Result.failure(validated.diagnostics)
    claims = validated.value
    resolved = profile.resolve(tuple(steps))
    if resolved.value is None:
        return Result.failure([*validated.diagnostics, *resolved.diagnostics])
    chosen = resolved.value
    steps = run_order(steps).value or ()  # validated: no cycle

    refused: list[Diagnostic] = []
    for step in steps:
        for run in chosen.get(step.key, ()):
            checked = _guarded(
                functools.partial(step.validate_run, run),
                PlanCode.STEP_VALIDATE_RUN_CRASHED,
                f"the validation of {type(step).__qualname__} {run.describe()}",
                step.key,
            )
            refused += [*checked.diagnostics, *(checked.value or ())]
    if any(d.level is Level.ERROR for d in refused):
        return Result.failure([*validated.diagnostics, *refused])

    first: dict[tuple[type[Step], frozenset[Claim], tuple[ActionRun, ...]], StepKey] = {}
    entries: list[PlanEntry] = []
    for step in steps:
        runs = chosen.get(step.key)
        decision: Decision
        left_out = _left_out(step, off or {})
        if left_out is not None:
            decision = Skipped(left_out)
        elif runs is None:
            decision = Skipped(SkipReason.NOT_IN_PROFILE)
        else:
            work = (type(step), frozenset(claims[step.key]), runs)
            earlier = first.setdefault(work, step.key) if claims[step.key] else step.key
            decision = Selected(runs) if earlier == step.key else Reused(by=earlier)
        entries.append(PlanEntry(step=step, decision=decision))
    keys = frozenset(s.key for s in steps)
    warnings = [
        Diagnostic.warning(
            PlanCode.NEEDS_SKIPPED,
            f"{step.key.describe()!r} needs {need!r}, skipped by profile {profile.name!r}: "
            "its outputs must already be there",
            step=step.key,
            hint=f"add {need!r} to the profile if they are not",
        )
        for step in steps
        if step.key in chosen and _left_out(step, off or {}) is None
        for need in step.needs
        if any(k not in chosen for k in resolve_needs(need, step.scope, keys))
    ]
    return Result.success(Plan(profile=profile, entries=tuple(entries)), [*validated.diagnostics, *warnings])


def _left_out(step: Step, off: Mapping[Variant, SkipReason]) -> SkipReason | None:
    """Why ``step``'s variants leave it out of this run (a common step: never)."""
    return next((off[v] for v in step.scope.variants() if v in off), None)
