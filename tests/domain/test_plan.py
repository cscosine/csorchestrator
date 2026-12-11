import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from csorchestrator.domain.claims import Claim, ClaimCode, Folder
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import PlanCode, Reused, Selected, Skipped, SkipReason, make_plan, run_order
from csorchestrator.domain.profile import (
    ALL,
    DEFAULT,
    AllSteps,
    GroupTarget,
    NamedActions,
    OnlyVariants,
    Profile,
    ProfileCode,
    Selection,
    StepTarget,
    TagTarget,
)
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Action, Step

INSTALL = Action(name="install")
CLEAN = Action(name="clean", effects=frozenset({Effect.DESTRUCTIVE}))
NET = Action(name="run", effects=frozenset({Effect.NETWORK}))

DOWNLOAD = Step(id="download/eigen3", tags=frozenset({"libs"}), default=NET)
CORE = Step(id="build/csCore", tags=frozenset({"libs", "build"}), needs=("download/eigen3",), extras=(INSTALL, CLEAN))
LIE = Step(id="build/csLie", tags=frozenset({"build"}), needs=("build/csCore",))
STEPS = [DOWNLOAD, CORE, LIE]
LINUX = PerVariant(Variant("linux"))
MAC = PerVariant(Variant("mac"))


class Code(StrEnum):
    DOWNLOAD_URL = "download.url"
    RULE = "rule.found"


def _codes(diagnostics: Iterable[Diagnostic]) -> list[str]:
    return [d.code for d in diagnostics]


def _profile(*selections: Selection) -> Profile:
    return Profile(name="p", selections=selections)


def _step(step_id: str, *actions: str) -> Selection:
    return Selection(target=StepTarget(step_id), actions=NamedActions(actions) if actions else DEFAULT)


def test_all_runs_every_default_action() -> None:
    result = make_plan(STEPS, ALL)
    assert result.ok and result.value is not None and result.diagnostics == ()
    plan = result.value
    assert plan.profile is ALL
    assert [(e.step.id, [a.name for a in e.actions]) for e in plan.selected] == [
        ("download/eigen3", ["run"]),
        ("build/csCore", ["run"]),
        ("build/csLie", ["run"]),
    ]
    assert plan.effects == {Effect.NETWORK}


def test_a_profile_selects_actions_and_skips_the_rest_with_a_warning() -> None:
    result = make_plan(
        STEPS, _profile(_step("build/csCore", "run", "install"), _step("build/csCore", "install", "clean"))
    )
    assert result.ok and result.value is not None
    plan = result.value
    core = plan.entry(StepKey("build/csCore"))
    assert core is not None and [a.name for a in core.actions] == ["run", "install", "clean"]
    assert core.decision.describe() == "runs: run, install, clean"
    lie = plan.entry(StepKey("build/csLie"))
    assert lie is not None and lie.decision == Skipped(SkipReason.NOT_IN_PROFILE) and lie.actions == ()
    assert lie.decision.describe() == "not in the profile"
    assert plan.entry(StepKey("nothing")) is None
    assert plan.effects == {Effect.DESTRUCTIVE}
    assert _codes(result.warnings) == [PlanCode.NEEDS_SKIPPED]
    assert result.warnings[0].step == StepKey("build/csCore")


def test_a_tag_selects_its_steps() -> None:
    result = make_plan(STEPS, _profile(Selection(target=TagTarget("build"))))
    assert result.ok and result.value is not None
    assert [e.step.id for e in result.value.selected] == ["build/csCore", "build/csLie"]


def test_profile_errors_are_all_reported() -> None:
    result = make_plan(
        STEPS, _profile(Selection(target=TagTarget("nothing")), _step("build/csLie", "clean"), _step("missing"))
    )
    assert not result.ok and result.value is None
    assert _codes(result.errors) == [
        ProfileCode.SELECTION_NOTHING,
        ProfileCode.ACTION_UNKNOWN,
        ProfileCode.SELECTION_NOTHING,
    ]
    assert result.errors[0].message == "profile 'p': tag 'nothing' selects no step"
    assert result.errors[1].message == "profile 'p': 'build/csLie' has no action 'clean'"
    assert result.errors[1].hint == "its actions: run"


def test_an_empty_profile_is_an_error() -> None:
    result = make_plan(STEPS, Profile(name="empty"))
    assert _codes(result.errors) == [ProfileCode.EMPTY]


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
        "step.needs.unknown",
        "step.id.duplicate",
    ]


def test_the_steps_run_after_the_steps_they_need() -> None:
    """The recipe's order wherever the graph allows it; a need declared later moves the step after it."""
    steps = [Step(id="app", needs=("b",)), Step(id="x"), Step(id="b", needs=("a",)), Step(id="a"), Step(id="y")]
    plan = make_plan(steps, ALL).value
    assert plan is not None and [e.step.id for e in plan.entries] == ["x", "a", "b", "app", "y"]
    in_order = [Step(id="a"), Step(id="b", needs=("a",)), Step(id="c")]
    assert [s.id for s in run_order(in_order).value or ()] == ["a", "b", "c"]  # kept as it is


def test_a_cycle_of_needs_fails_before_the_run() -> None:
    steps = [Step(id="x"), Step(id="a", needs=("c",)), Step(id="b", needs=("a",)), Step(id="c", needs=("b",))]
    result = make_plan(steps, ALL)
    assert _codes(result.errors) == [PlanCode.NEEDS_CYCLE]
    assert result.errors[0].message == "a cycle of needs: 'a' needs 'c' needs 'b' needs 'a'"
    assert _codes(make_plan([Step(id="self", needs=("self",))], ALL).errors) == [PlanCode.NEEDS_CYCLE]


@dataclass(frozen=True, kw_only=True)
class _Download(Step):
    url: str = ""

    def validate(self) -> tuple[Diagnostic, ...]:
        if self.url.startswith("https://"):
            return ()
        return (Diagnostic.error(Code.DOWNLOAD_URL, f"not an https URL: {self.url!r}", step=self.key),)


@dataclass(frozen=True, kw_only=True)
class _Broken(Step):
    def validate(self) -> tuple[Diagnostic, ...]:
        raise ValueError("bug")

    def claims(self) -> tuple[Claim, ...]:
        raise KeyError("bug")


@dataclass(frozen=True, kw_only=True)
class _Checkout(Step):
    repo: str
    folder: str

    def claims(self) -> tuple[Claim, ...]:
        return (Claim(Folder(PurePosixPath(self.folder)), f"git {self.repo}@main"),)


def test_a_step_type_adds_its_own_rules_checked_on_every_step() -> None:
    good = _Download(id="good", url="https://example.org/a.tar.gz")
    bad = _Download(id="bad", url="ftp://example.org/a")
    result = make_plan([good, bad], _profile(_step("good")))  # "bad" is not selected: still checked, like a compiler
    assert not result.ok and [(d.code, d.step) for d in result.errors] == [(Code.DOWNLOAD_URL, StepKey("bad"))]


def test_step_code_that_raises_is_reported() -> None:
    result = make_plan([_Broken(id="x")], ALL)
    assert _codes(result.errors) == [PlanCode.STEP_VALIDATE_CRASHED, PlanCode.STEP_CLAIMS_CRASHED]
    assert "ValueError: bug" in result.errors[0].message and "_Broken" in result.errors[0].message


def test_two_steps_writing_one_folder_differently_is_an_error_even_if_not_selected() -> None:
    steps = [
        _Checkout(id="checkout/a", repo="csCore", folder="src/a"),
        _Checkout(id="checkout/b", repo="csLie", folder="src/a"),
    ]
    result = make_plan(steps, _profile(_step("checkout/a")))
    assert [(d.code, d.step) for d in result.errors] == [(ClaimCode.CONFLICT, StepKey("checkout/b"))]


def test_the_same_work_is_done_once() -> None:
    steps: list[Step] = [
        _Checkout(id="checkout/core", repo="csCore", folder="src/core", scope=LINUX),
        _Checkout(id="checkout/core", repo="csCore", folder="src/core", scope=MAC),
        Step(id="plain-1"),
        Step(id="plain-2"),  # no claims: never merged
    ]
    result = make_plan(steps, ALL)
    assert result.ok and result.value is not None
    decisions = [e.decision for e in result.value.entries]
    assert (
        decisions[1] == Reused(by=StepKey("checkout/core", LINUX))
        and decisions[1].describe() == "done by 'checkout/core [linux]'"
    )
    assert [type(d) for d in decisions] == [Selected, Reused, Selected, Selected]
    assert [e.step.key.describe() for e in result.value.selected] == ["checkout/core [linux]", "plain-1", "plain-2"]


def test_plan_rules_see_every_step() -> None:
    def one_build_per_tag(steps: Sequence[Step]) -> list[Diagnostic]:
        return [Diagnostic.warning(Code.RULE, f"{len(steps)} steps")]

    def broken_rule(steps: Sequence[Step]) -> list[Diagnostic]:
        raise RuntimeError("rule bug")

    warned = make_plan(STEPS, ALL, rules=[one_build_per_tag])
    assert warned.ok and [(d.code, d.message) for d in warned.warnings] == [(Code.RULE, "3 steps")]
    failed = make_plan(STEPS, ALL, rules=[broken_rule])
    assert _codes(failed.errors) == [PlanCode.RULE_CRASHED] and "broken_rule" in failed.errors[0].message


def test_a_step_is_its_id_and_scope() -> None:
    steps = [
        Step(id="checkout/core"),
        Step(id="build/core", scope=LINUX, needs=("checkout/core",)),  # the common checkout
        Step(id="build/core", scope=MAC, needs=("checkout/core",)),  # the same id in another variant: another step
        Step(id="test/core", scope=LINUX, needs=("build/core",)),  # the build of its own variant
    ]
    result = make_plan(steps, ALL)
    assert result.ok and result.value is not None
    assert [e.step.key.describe() for e in result.value.selected] == [
        "checkout/core",
        "build/core [linux]",
        "build/core [mac]",
        "test/core [linux]",
    ]
    only_linux = make_plan(steps, _profile(_step("test/core")))
    assert [d.step for d in only_linux.warnings] == [StepKey("test/core", LINUX)]  # needs build/core [linux]


def test_the_same_id_twice_in_one_scope_is_a_duplicate() -> None:
    result = make_plan(
        [Step(id="a", scope=LINUX), Step(id="a", scope=LINUX), Step(id="b", scope=MAC, needs=("x",))], ALL
    )
    assert [(d.code, d.step) for d in result.errors] == [
        (PlanCode.STEP_ID_DUPLICATE, StepKey("a", LINUX)),
        (PlanCode.STEP_NEEDS_UNKNOWN, StepKey("b", MAC)),
    ]
    assert result.errors[0].message == "two steps are 'a [linux]'"


def test_a_selection_keeps_only_some_variants_and_every_common_step() -> None:
    steps = [
        Step(id="checkout/core"),
        Step(id="build/core", scope=LINUX, needs=("checkout/core",)),
        Step(id="build/core", scope=MAC, needs=("checkout/core",)),
        Step(id="build/lie", scope=LINUX),
        Step(id="build/lie", scope=MAC),
    ]
    linux = (OnlyVariants(frozenset({"linux"})),)
    profile = Profile(
        name="p",
        selections=(
            Selection(target=AllSteps(), variants=linux),  # everything, linux only
            Selection(target=StepTarget("build/lie")),  # and build/lie in every variant
        ),
    )
    result = make_plan(steps, profile)
    assert result.ok and result.value is not None
    assert [(e.step.key.describe(), e.decision.describe()) for e in result.value.entries] == [
        ("checkout/core", "runs: run"),
        ("build/core [linux]", "runs: run"),
        ("build/core [mac]", "not in the profile"),
        ("build/lie [linux]", "runs: run"),
        ("build/lie [mac]", "runs: run"),
    ]


def test_variant_errors() -> None:
    mac = (OnlyVariants(frozenset({"mac"})),)
    linux = (OnlyVariants(frozenset({"linux"})),)
    steps = [Step(id="a", scope=LINUX), Step(id="b", scope=MAC)]
    result = make_plan(steps, Profile(name="p", selections=(Selection(target=StepTarget("a"), variants=mac),)))
    assert [d.message for d in result.errors] == ["profile 'p': step 'a' is in none of the variants selected"]
    other = (OnlyVariants(frozenset({"windows"})),)
    result = make_plan(steps, Profile(name="p", selections=(Selection(target=StepTarget("a"), variants=other),)))
    assert [(d.code, d.hint) for d in result.errors] == [(ProfileCode.VARIANT_UNKNOWN, "the variants: linux, mac")]
    assert make_plan(steps, Profile(name="p", selections=(Selection(target=AllSteps(), variants=linux),))).ok


def test_tags_are_validated() -> None:
    result = make_plan([Step(id="a", tags=frozenset({"ok", "not ok", "-x"}))], ALL)
    assert [(d.code, d.message) for d in result.errors] == [
        (PlanCode.STEP_TAG_INVALID, "invalid tag '-x'"),
        (PlanCode.STEP_TAG_INVALID, "invalid tag 'not ok'"),
    ]


def test_a_group_is_validated_and_selected() -> None:
    result = make_plan([Step(id="a", group="not ok")], ALL)
    assert [(d.code, d.message) for d in result.errors] == [(PlanCode.STEP_GROUP_INVALID, "invalid group 'not ok'")]
    profile = Profile(name="p", selections=(Selection(target=GroupTarget("libs")),))
    plan = make_plan([Step(id="a", group="libs"), Step(id="b"), Step(id="c", group="libs")], profile).value
    assert plan is not None and [e.step.id for e in plan.selected] == ["a", "c"]


def test_the_steps_of_a_variant_left_out_are_skipped_with_why() -> None:
    steps = [
        Step(id="get"),
        Step(id="build", needs=("get",), scope=LINUX),
        Step(id="build", needs=("get",), scope=MAC),
        Step(id="test", needs=("build",), scope=MAC),
    ]
    result = make_plan(steps, ALL, off={MAC.variant: SkipReason.NOT_HERE})
    plan = result.value
    assert plan is not None and not result.diagnostics  # a step left out is no missing need
    decisions = {e.step.key.describe(): e.decision for e in plan.entries}
    assert isinstance(decisions["get"], Selected) and isinstance(decisions["build [linux]"], Selected)
    assert decisions["build [mac]"] == Skipped(SkipReason.NOT_HERE)
    assert decisions["test [mac]"] == Skipped(SkipReason.NOT_HERE)
    chosen = make_plan(steps, ALL, off={LINUX.variant: SkipReason.NOT_CHOSEN}).value
    linux = chosen.entry(steps[1].key) if chosen is not None else None
    assert linux is not None and linux.decision == Skipped(SkipReason.NOT_CHOSEN)


def test_a_large_recipe_is_planned_at_once() -> None:
    """Thousands of steps, each needing others and claiming a folder: the plan grows with the recipe, not with its
    square (a project with many variants re-plans at each choice in the UIs)."""
    variants = [PerVariant(Variant(f"v{i}")) for i in range(20)]
    steps: list[Step] = [_Checkout(id=f"get/{n}", folder=f"src/{n}", repo=str(n)) for n in range(150)]
    steps += [Step(id=f"build/{n}", needs=(f"get/{n}",), scope=v) for n in range(150) for v in variants]
    started = time.perf_counter()
    plan = make_plan(steps, ALL).value
    assert plan is not None and len(plan.selected) == len(steps)
    assert time.perf_counter() - started < 3  # quadratic, it took about 15 s


def test_a_common_step_needing_an_id_of_the_variants_steps_comes_after_every_one() -> None:
    """A release after every variant's part; a step of a variant never needs another variant's."""
    a, b = PerVariant(Variant("a")), PerVariant(Variant("b"))
    steps = [Step(id="release", needs=("part",)), Step(id="part", scope=a), Step(id="part", scope=b)]
    ordered = run_order(steps).value
    assert ordered is not None and [s.key for s in ordered][-1] == StepKey("release")
    assert make_plan(steps, ALL).ok
    other = make_plan([Step(id="x", scope=a, needs=("only-b",)), Step(id="only-b", scope=b)], ALL)
    assert [d.code for d in other.errors] == [PlanCode.STEP_NEEDS_UNKNOWN]
