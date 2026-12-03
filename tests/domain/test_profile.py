from csorchestrator.domain.profile import (
    ALL,
    DEFAULT,
    EVERY_VARIANT,
    AllSteps,
    KeyTarget,
    OnlyVariants,
    Selection,
    StepTarget,
    TagTarget,
)
from csorchestrator.domain.scope import COMMON, PerVariant, Variant
from csorchestrator.domain.step import Step


def test_targets() -> None:
    step = Step(id="build/a", tags=frozenset({"libs"}))
    assert StepTarget("build/a").matches(step) and not StepTarget("b").matches(step)
    assert TagTarget("libs").matches(step) and not TagTarget("apps").matches(step)
    assert AllSteps().matches(step)
    assert [t.describe() for t in (StepTarget("a"), TagTarget("libs"), AllSteps())] == [
        "step 'a'",
        "tag 'libs'",
        "every step",
    ]


def test_a_key_target_is_one_step_in_one_scope() -> None:
    debug = Step(id="build", scope=PerVariant(Variant("debug")))
    release = Step(id="build", scope=PerVariant(Variant("release")))
    target = KeyTarget(debug.key)
    assert target.matches(debug) and not target.matches(release)
    assert target.describe() == "step 'build [debug]'"


def test_variant_filters() -> None:
    debug, release = Variant("debug"), Variant("release")
    only_debug = OnlyVariants(frozenset({debug}))
    assert only_debug.admits(PerVariant(debug)) and not only_debug.admits(PerVariant(release))
    assert only_debug.admits(COMMON)  # shared by every variant
    assert EVERY_VARIANT.admits(PerVariant(release)) and EVERY_VARIANT.named() == frozenset()
    assert only_debug.named() == {debug}


def test_all_selects_every_step_with_its_default_action_in_every_variant() -> None:
    assert ALL.name == "all" and ALL.selections == (Selection(target=AllSteps(), actions=DEFAULT),)
    assert ALL.selections[0].variants == EVERY_VARIANT
