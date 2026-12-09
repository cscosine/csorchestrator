from csorchestrator.domain.configuration import EVERY_CONFIGURATION
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion, Platform
from csorchestrator.domain.profile import (
    ALL,
    DEFAULT,
    AllSteps,
    KeyTarget,
    OnlyCompilers,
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
    only_debug = OnlyVariants(frozenset({"debug"}))
    assert only_debug.admits(PerVariant(debug)) and not only_debug.admits(PerVariant(release))
    assert only_debug.admits(COMMON)  # shared by every variant
    assert only_debug.unknown(frozenset({debug})) == ()
    assert only_debug.unknown(frozenset({release})) == ("no step is in variant 'debug'",)


def test_compiler_filters_keep_build_variants_of_those_compilers() -> None:
    gcc, clang = _build_variant(Compiler.GCC), _build_variant(Compiler.CLANG)
    only_gcc = OnlyCompilers(frozenset({Compiler.GCC}))
    assert only_gcc.admits(PerVariant(gcc)) and not only_gcc.admits(PerVariant(clang))
    assert not only_gcc.admits(PerVariant(Variant("named-only")))  # no platform, no compiler
    assert only_gcc.admits(COMMON)
    assert only_gcc.unknown(frozenset({clang})) == ("no step is in a variant of compiler 'gcc'",)


def _build_variant(compiler: Compiler) -> Variant:
    platform = Platform(
        host=Host.LINUX,
        os_version=OsVersion.UBUNTU_24_04,
        architecture=Architecture.X64,
        compiler=compiler,
        generator=Generator.NINJA,
    )
    return Variant(f"linux-{compiler.value}", platform)


def test_which_generators_are_multi_config() -> None:
    assert [g for g in Generator if not g.multi_config] == [Generator.NINJA]


def test_all_selects_every_step_with_its_default_action_in_every_variant() -> None:
    assert ALL.name == "all" and ALL.selections == (Selection(target=AllSteps(), actions=DEFAULT),)
    assert ALL.selections[0].variants == () and ALL.selections[0].configurations == EVERY_CONFIGURATION
