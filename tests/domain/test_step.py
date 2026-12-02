from dataclasses import dataclass

from csorchestrator.domain.effects import Effect
from csorchestrator.domain.scope import COMMON
from csorchestrator.domain.step import DEFAULT_ACTION, Action, Step

CLEAN = Action(name="clean", description="delete the build folder", effects=frozenset({Effect.DESTRUCTIVE}))


def test_actions_are_the_default_then_the_extras() -> None:
    step = Step(id="build/csCore", extras=(CLEAN,))
    assert step.actions == (DEFAULT_ACTION, CLEAN)
    assert step.action("clean") is CLEAN
    assert step.action("run") is DEFAULT_ACTION
    assert step.action("missing") is None


def test_destructive_and_label() -> None:
    assert CLEAN.destructive and not DEFAULT_ACTION.destructive
    assert Step(id="a").label == "a"
    assert Step(id="a", title="Build A").label == "Build A"


def test_defaults_common_no_claims_no_own_rules() -> None:
    step = Step(id="a")
    assert step.scope is COMMON and step.claims() == () and step.validate() == ()


def test_a_kind_of_step_adds_its_fields() -> None:
    @dataclass(frozen=True, kw_only=True)
    class Sleep(Step):
        seconds: float

    step = Sleep(id="sleep", seconds=0.5, tags=frozenset({"fake"}))
    assert step.seconds == 0.5 and "fake" in step.tags
