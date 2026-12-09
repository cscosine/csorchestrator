"""Configurations: an axis of a step's actions, chosen per selection (S2c)."""

from dataclasses import dataclass

from csorchestrator.domain.configuration import (
    EVERY_CONFIGURATION,
    Configuration,
    OnlyConfigurations,
    describe_configurations,
)
from csorchestrator.domain.plan import PlanCode, make_plan
from csorchestrator.domain.profile import (
    ALL,
    AllSteps,
    NamedActions,
    Profile,
    ProfileCode,
    Selection,
    StepTarget,
)
from csorchestrator.domain.step import Action, ActionRun, Step

DEBUG, RELEASE, PARANOID = Configuration("debug"), Configuration("release"), Configuration("paranoid")
BUILD, TEST = Action(name="build"), Action(name="test")


@dataclass(frozen=True, kw_only=True)
class Configured(Step):
    built: tuple[Configuration, ...] = (DEBUG, RELEASE)
    extras: tuple[Action, ...] = (BUILD, TEST)

    def configurations(self) -> tuple[Configuration, ...]:
        return self.built


CHECKOUT = Step(id="checkout")
CORE = Configured(id="build/core", needs=("checkout",))
EIGEN = Configured(id="build/eigen", built=(RELEASE,))
STEPS = [CHECKOUT, CORE, EIGEN]


def _only(*configurations: Configuration) -> OnlyConfigurations:
    return OnlyConfigurations(frozenset(configurations))


def _runs(profile: Profile, steps: list[Step] = STEPS) -> list[tuple[str, str]]:
    result = make_plan(steps, profile)
    assert result.ok and result.value is not None, result.errors
    return [(e.step.id, e.decision.describe()) for e in result.value.entries]


def test_the_filters() -> None:
    assert EVERY_CONFIGURATION.choose((RELEASE, DEBUG)) == (RELEASE, DEBUG)
    assert _only(DEBUG).choose((RELEASE, DEBUG)) == (DEBUG,)
    assert _only(DEBUG).named() == {DEBUG} and EVERY_CONFIGURATION.named() == frozenset()
    assert describe_configurations((DEBUG, RELEASE)) == "debug, release"
    assert ActionRun(BUILD).describe() == "build" and ActionRun(BUILD, (DEBUG,)).describe() == "build (debug)"


def test_every_configuration_of_each_step_by_default() -> None:
    assert _runs(ALL) == [
        ("checkout", "runs: run"),
        ("build/core", "runs: run (debug, release)"),
        ("build/eigen", "runs: run (release)"),
    ]


def test_a_filter_keeps_some_and_skips_the_steps_left_with_none() -> None:
    debug_only = Profile(name="d", selections=(Selection(target=AllSteps(), configurations=_only(DEBUG)),))
    assert _runs(debug_only) == [
        ("checkout", "runs: run"),  # no configurations: not filtered
        ("build/core", "runs: run (debug)"),
        ("build/eigen", "not in the profile"),  # release only
    ]


def test_selections_merge_per_action_in_the_steps_order() -> None:
    profile = Profile(
        name="p",
        selections=(
            Selection(target=StepTarget("build/core"), actions=NamedActions(("build",)), configurations=_only(RELEASE)),
            Selection(
                target=StepTarget("build/core"), actions=NamedActions(("build", "test")), configurations=_only(DEBUG)
            ),
        ),
    )
    plan = make_plan(STEPS, profile).value
    assert plan is not None
    entry = plan.entry(CORE.key)
    assert entry is not None and entry.runs == (ActionRun(BUILD, (DEBUG, RELEASE)), ActionRun(TEST, (DEBUG,)))
    assert entry.actions == (BUILD, TEST)


def test_a_configuration_no_selected_step_has_is_an_error() -> None:
    profile = Profile(name="p", selections=(Selection(target=StepTarget("build/eigen"), configurations=_only(DEBUG)),))
    errors = make_plan(STEPS, profile).errors
    assert [(d.code, d.message, d.hint) for d in errors] == [
        (
            ProfileCode.CONFIGURATION_UNKNOWN,
            "profile 'p': step 'build/eigen': no step selected has configuration 'debug'",
            "their configurations: release",
        )
    ]
    on_checkout = Profile(name="p", selections=(Selection(target=StepTarget("checkout"), configurations=_only(DEBUG)),))
    assert [d.hint for d in make_plan(STEPS, on_checkout).errors] == ["the steps selected have no configurations"]


def test_configuration_names_are_validated() -> None:
    steps = [Configured(id="b", built=(DEBUG, Configuration("not ok"), DEBUG))]
    errors = make_plan(steps, ALL).errors
    assert [(d.code, d.message) for d in errors] == [
        (PlanCode.STEP_CONFIGURATION_INVALID, "invalid configuration name 'not ok'"),
        (PlanCode.STEP_CONFIGURATION_DUPLICATE, "two configurations are named 'debug'"),
    ]


@dataclass(frozen=True, kw_only=True)
class _Broken(Step):
    def configurations(self) -> tuple[Configuration, ...]:
        raise RuntimeError("boom")


def test_a_crash_in_configurations_is_a_diagnostic() -> None:
    errors = make_plan([_Broken(id="b")], ALL).errors
    assert [d.code for d in errors] == [PlanCode.STEP_CONFIGURATIONS_CRASHED]
