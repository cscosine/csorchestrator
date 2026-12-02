from collections.abc import Iterable

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.profile import ALL, Profile, Selection
from csorchestrator.domain.step import Action, Step

INSTALL = Action(name="install")
CLEAN = Action(name="clean", effects=frozenset({Effect.DESTRUCTIVE}))
NET = Action(name="run", effects=frozenset({Effect.NETWORK}))

DOWNLOAD = Step(id="download/eigen3", tags=frozenset({"libs"}), default=NET)
CORE = Step(id="build/csCore", tags=frozenset({"libs", "build"}), needs=("download/eigen3",), extras=(INSTALL, CLEAN))
LIE = Step(id="build/csLie", tags=frozenset({"build"}), needs=("build/csCore",))
STEPS = [DOWNLOAD, CORE, LIE]


def _codes(diagnostics: Iterable[Diagnostic]) -> list[str]:
    return [d.code for d in diagnostics]


def _profile(*selections: str) -> Profile:
    parsed = [Selection.parse(s).value for s in selections]
    return Profile(name="p", selections=tuple(s for s in parsed if s is not None))


def test_all_runs_every_default_action() -> None:
    result = make_plan(STEPS, ALL)
    assert result.ok and result.value is not None and result.diagnostics == ()
    plan = result.value
    assert plan.profile == "all"
    assert [(e.step.id, [a.name for a in e.actions]) for e in plan.selected] == [
        ("download/eigen3", ["run"]),
        ("build/csCore", ["run"]),
        ("build/csLie", ["run"]),
    ]
    assert plan.effects == {Effect.NETWORK}


def test_a_profile_selects_actions_and_skips_the_rest_with_a_warning() -> None:
    result = make_plan(STEPS, _profile("build/csCore:run+install", "build/csCore:install+clean"))
    assert result.ok and result.value is not None
    plan = result.value
    core = plan.entry("build/csCore")
    assert core is not None and [a.name for a in core.actions] == ["run", "install", "clean"]
    lie = plan.entry("build/csLie")
    assert lie is not None and not lie.selected and lie.skipped == "not in profile 'p'"
    assert plan.entry("nothing") is None
    assert plan.effects == {Effect.DESTRUCTIVE}
    assert _codes(result.warnings) == ["plan.needs.skipped"]
    assert result.warnings[0].step_id == "build/csCore"


def test_a_tag_selects_its_steps() -> None:
    result = make_plan(STEPS, _profile("tag:build"))
    assert result.ok and result.value is not None
    assert [e.step.id for e in result.value.selected] == ["build/csCore", "build/csLie"]


def test_profile_errors_are_all_reported() -> None:
    result = make_plan(STEPS, _profile("tag:nothing", "build/csLie:clean", "missing"))
    assert not result.ok and result.value is None
    assert _codes(result.errors) == [
        "profile.selection.nothing",
        "profile.action.unknown",
        "profile.selection.nothing",
    ]
    assert result.errors[1].hint == "its actions: run"


def test_step_errors_are_all_reported() -> None:
    steps = [
        Step(id="-bad", extras=(Action(name="Bad"),)),
        Step(id="a", needs=("b", "nowhere"), extras=(Action(name="x"), Action(name="x"))),
        Step(id="b"),
        Step(id="b"),
    ]
    result = make_plan(steps, ALL)
    assert not result.ok
    assert _codes(result.errors) == [
        "step.id.invalid",
        "step.action.invalid",
        "step.action.duplicate",
        "step.needs.order",
        "step.needs.unknown",
        "step.id.duplicate",
    ]
