import pytest

from csorchestrator.domain.profile import (
    ALL,
    DEFAULT,
    ActionChoice,
    AllSteps,
    NamedActions,
    ProfileCode,
    Selection,
    StepTarget,
    TagTarget,
    Target,
)
from csorchestrator.domain.step import Step


@pytest.mark.parametrize(
    ("text", "target", "actions"),
    [
        ("build/csCore", StepTarget("build/csCore"), DEFAULT),
        ("build/csCore:build+install", StepTarget("build/csCore"), NamedActions(("build", "install"))),
        ("tag:libs", TagTarget("libs"), DEFAULT),
        (" tag:libs:clean ", TagTarget("libs"), NamedActions(("clean",))),
    ],
)
def test_parse(text: str, target: Target, actions: ActionChoice) -> None:
    result = Selection.parse(text)
    assert result.value == Selection(target=target, actions=actions)


@pytest.mark.parametrize("text", ["", ":build", "a:", "a:Build", "a:build+", "a b", "-a", "tag:"])
def test_parse_refuses(text: str) -> None:
    result = Selection.parse(text)
    assert not result.ok
    assert result.errors[0].code is ProfileCode.SELECTION_INVALID


def test_targets() -> None:
    step = Step(id="build/a", tags=frozenset({"libs"}))
    assert StepTarget("build/a").matches(step) and not StepTarget("b").matches(step)
    assert TagTarget("libs").matches(step) and not TagTarget("apps").matches(step)
    assert AllSteps().matches(step)
    assert [t.describe() for t in (StepTarget("a"), TagTarget("libs"), AllSteps())] == ["'a'", "tag:libs", "every step"]


def test_all_selects_every_step_with_its_default_action() -> None:
    assert ALL.name == "all" and ALL.selections == (Selection(target=AllSteps(), actions=DEFAULT),)
