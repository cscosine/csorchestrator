"""The CMake step: folders, claims, rules, the order of its actions, its commands."""

import dataclasses
from pathlib import Path, PurePosixPath

from csorchestrator.domain.checkout import Checkout, CheckoutMode
from csorchestrator.domain.claims import Folder
from csorchestrator.domain.configuration import EVERY_CONFIGURATION, Configuration, OnlyConfigurations
from csorchestrator.domain.cscmake_build import (
    BUILD,
    CLEAN,
    CONFIGURE,
    DELETE_BUILD,
    DELETE_INSTALL,
    FRESH,
    INSTALL,
    RUN,
    TEST,
    THE_PROJECT,
    BuildOrder,
    CsCMakeBuild,
    CsCMakeCode,
    FromCheckout,
    commands,
    name_sources,
)
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.profile import NamedActions, Profile, Selection, StepTarget
from csorchestrator.domain.scope import COMMON, PerVariant, Variant
from csorchestrator.domain.step import DELETE, Step
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE

NINJA = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
MULTI = cscmake.variant(
    Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.CLANG, Generator.NINJA_MULTI_CONFIG
)
FMT = Checkout(id="fmt", url="file:///fmt", ref="main", folder=PurePosixPath("src/fmt"))
CSCMAKE = Checkout(id="csCMake", url="file:///csCMake", ref="main", folder=PurePosixPath("csCMake"))


def _build(variant: Variant = NINJA, **more: object) -> CsCMakeBuild:
    fields: dict[str, object] = {
        "id": "build/fmt",
        "source": FromCheckout("fmt"),
        "variant": variant,
        "configurations": (DEBUG, RELEASE),
        "cscmake": "csCMake",
    }
    return cscmake.build(**(fields | more))  # type: ignore[arg-type]


def _named(*steps: Step) -> tuple[Step, ...]:
    return name_sources((CSCMAKE, FMT, *steps), "myproject")


def _one(*steps: Step) -> CsCMakeBuild:
    (build,) = [s for s in _named(*steps) if isinstance(s, CsCMakeBuild)]
    return build


def test_the_checkout_and_cscmake_are_needs() -> None:
    assert _build().needs == ("fmt", "csCMake")


def test_the_folders_of_a_single_config_generator() -> None:
    build = _one(_build())
    v = NINJA.name
    assert build.source_name == "fmt"
    assert build.build_folder(DEBUG) == PurePosixPath(f"build/{v}/fmt/debug")
    assert build.build_folders((DEBUG, RELEASE, DEBUG)) == (
        PurePosixPath(f"build/{v}/fmt/debug"),
        PurePosixPath(f"build/{v}/fmt/release"),
    )
    assert (build.install_folder, build.deploy_folder) == (
        PurePosixPath(f"install/{v}/fmt"),
        PurePosixPath(f"deploy/{v}/fmt"),
    )
    assert [c.resource for c in build.claims()] == [
        Folder(PurePosixPath(f"build/{v}/fmt/debug")),
        Folder(PurePosixPath(f"build/{v}/fmt/release")),
        Folder(PurePosixPath(f"install/{v}/fmt")),
        Folder(PurePosixPath(f"deploy/{v}/fmt")),
    ]


def test_a_multi_config_generator_has_one_build_folder() -> None:
    build = _one(_build(MULTI))
    folder = PurePosixPath(f"build/{MULTI.name}/fmt")
    assert build.multi_config and build.build_folder(DEBUG) == build.build_folder(RELEASE) == folder
    assert [c.resource for c in build.claims()][0] == Folder(folder) and len(build.claims()) == 3


def test_the_project_is_named_by_its_folder() -> None:
    build = _one(_build(source=THE_PROJECT, cscmake=None))
    assert build.source_name == "myproject" and build.needs == ()
    assert build.install_folder == PurePosixPath(f"install/{NINJA.name}/myproject")


def test_what_each_delete_deletes() -> None:
    build = _one(_build())
    folders = [str(c.resource.path) for c in build.deleted_by(DELETE_BUILD, (DEBUG,)) or ()]
    assert folders == [f"build/{NINJA.name}/fmt/debug"]
    folders = [str(c.resource.path) for c in build.deleted_by(DELETE_INSTALL, (DEBUG,)) or ()]
    assert folders == [f"install/{NINJA.name}/fmt", f"deploy/{NINJA.name}/fmt"]
    assert build.deleted_by(DELETE, ()) == build.claims()
    assert build.deleted_by(BUILD, (DEBUG,)) is None
    multi = _one(_build(MULTI))
    assert [str(c.resource.path) for c in multi.deleted_by(DELETE_BUILD, (DEBUG,)) or ()] == [f"build/{MULTI.name}/fmt"]


def _delete_build(variant: Variant, *configurations: Configuration) -> Profile:
    chosen = OnlyConfigurations(frozenset(configurations)) if configurations else EVERY_CONFIGURATION
    target = StepTarget("build/fmt")
    return Profile(
        name="p", selections=(Selection(target=target, actions=NamedActions(("delete-build",)), configurations=chosen),)
    )


def test_a_shared_build_folder_is_deleted_for_every_configuration_or_not_at_all() -> None:
    """Multi-config: one folder for all; delete-build on some configurations would delete the others too."""
    refused = make_plan(_named(_build(MULTI)), _delete_build(MULTI, DEBUG))
    assert [d.code for d in refused.errors] == [CsCMakeCode.DELETE_SHARED]
    assert "delete-build on debug only: its build folder is shared by debug, release" in refused.errors[0].message
    assert refused.errors[0].hint is not None and "clean" in refused.errors[0].hint
    assert make_plan(_named(_build(MULTI)), _delete_build(MULTI)).value is not None  # every configuration
    assert make_plan(_named(_build(NINJA)), _delete_build(NINJA, DEBUG)).value is not None  # its own folder
    clean = Profile(
        name="p",
        selections=(
            Selection(
                target=StepTarget("build/fmt"),
                actions=NamedActions(("clean",)),
                configurations=OnlyConfigurations(frozenset({DEBUG})),
            ),
        ),
    )
    assert make_plan(_named(_build(MULTI)), clean).value is not None  # clean is per configuration


def test_a_build_needs_a_build_variant_and_presets() -> None:
    plain = dataclasses.replace(_build(), scope=PerVariant(Variant("plain")))
    assert [d.code for d in plain.validate()] == [CsCMakeCode.VARIANT]
    assert [d.code for d in dataclasses.replace(_build(), scope=COMMON).validate()] == [CsCMakeCode.VARIANT]
    assert [d.code for d in _build(configurations=()).validate()] == [CsCMakeCode.PRESETS]
    empty = dataclasses.replace(_build(), presets=(dataclasses.replace(_build().presets[0], test=" "),))
    assert [d.code for d in empty.validate()] == [CsCMakeCode.PRESETS]


def _codes(*steps: Step) -> list[str]:
    return [d.code for d in make_plan(name_sources(steps, "p"), _ALL_BUILDS).errors]


_ALL_BUILDS = Profile(name="p", selections=(Selection(target=StepTarget("build/fmt")),))


def test_a_built_checkout_is_a_checkout_of_the_recipe_in_src() -> None:
    assert _codes(CSCMAKE, FMT, _build()) == []
    assert _codes(CSCMAKE, FMT, _build(source=FromCheckout("nothing"), needs=())) == [
        "step.needs.unknown",
        CsCMakeCode.SOURCE_UNKNOWN,
        CsCMakeCode.SOURCE_UNNAMED,
    ]
    other = Step(id="fmt")
    assert _codes(CSCMAKE, other, _build()) == [CsCMakeCode.SOURCE_NOT_A_CHECKOUT, CsCMakeCode.SOURCE_UNNAMED]
    elsewhere = dataclasses.replace(FMT, folder=PurePosixPath("libs/fmt"))
    assert _codes(CSCMAKE, elsewhere, _build()) == [CsCMakeCode.SOURCE_FOLDER]


def test_a_built_checkout_cannot_be_ones_own_folder() -> None:
    own = dataclasses.replace(FMT, local_path=Path(Path.cwd().anchor, "me", "fmt"), mode=CheckoutMode.KEEP)
    result = make_plan(name_sources((CSCMAKE, own, _build()), "p"), _ALL_BUILDS)
    (error,) = result.errors
    assert error.code == CsCMakeCode.SOURCE_OWN_PATH
    assert error.hint is not None and "src/fmt, with mode keep" in error.hint


def test_its_actions_run_in_its_order_whatever_the_profile_says() -> None:
    profile = Profile(
        name="p", selections=(Selection(target=StepTarget("build/fmt"), actions=NamedActions(("test", "build"))),)
    )
    plan = make_plan(_named(_build()), profile).value
    assert plan is not None
    entry = next(e for e in plan.entries if e.step.id == "build/fmt")
    assert entry.actions == (BUILD, TEST)


def _words(
    action: object,
    configurations: tuple[Configuration, ...],
    cached: bool = False,
    multi: bool = False,
    order: BuildOrder = BuildOrder.BY_PHASE,
) -> list[str]:
    build = _one(_build(MULTI if multi else NINJA, order=order))
    planned = commands(build, action, configurations, lambda _: cached)  # type: ignore[arg-type]
    assert planned is not None
    return [" ".join(c.words) for c in planned]


def test_the_commands_of_each_action() -> None:
    v = NINJA.name
    assert _words(RUN, (DEBUG,)) == [
        f"cmake --preset {v}-debug",
        f"cmake --build --preset build-{v}-debug",
        f"cmake --build --preset install-{v}-debug",
        f"ctest --preset test-{v}-debug",
    ]
    assert _words(CONFIGURE, (DEBUG, RELEASE)) == [f"cmake --preset {v}-debug", f"cmake --preset {v}-release"]
    assert _words(FRESH, (DEBUG,)) == [f"cmake --preset {v}-debug --fresh"]
    assert _words(BUILD, (DEBUG,)) == [f"cmake --preset {v}-debug", f"cmake --build --preset build-{v}-debug"]
    assert _words(BUILD, (DEBUG,), cached=True) == [f"cmake --build --preset build-{v}-debug"]
    assert _words(INSTALL, (DEBUG,), cached=True) == [f"cmake --build --preset install-{v}-debug"]
    assert _words(TEST, (RELEASE,)) == [f"ctest --preset test-{v}-release"]
    assert _words(CLEAN, (DEBUG,)) == []  # nothing built
    assert _words(CLEAN, (DEBUG,), cached=True) == [f"cmake --build --preset build-{v}-debug --target clean"]
    assert commands(_one(_build()), DELETE, (DEBUG,), lambda _: True) is None


def test_a_run_goes_phase_by_phase_every_configuration_built_before_any_is_tested() -> None:
    v = NINJA.name
    assert _words(RUN, (DEBUG, RELEASE)) == [
        f"cmake --preset {v}-debug",
        f"cmake --preset {v}-release",
        f"cmake --build --preset build-{v}-debug",
        f"cmake --build --preset build-{v}-release",
        f"cmake --build --preset install-{v}-debug",
        f"cmake --build --preset install-{v}-release",
        f"ctest --preset test-{v}-debug",
        f"ctest --preset test-{v}-release",
    ]


def test_a_run_by_configuration_finishes_one_before_the_next() -> None:
    v = NINJA.name
    assert _words(RUN, (DEBUG, RELEASE), order=BuildOrder.BY_CONFIGURATION) == [
        f"cmake --preset {v}-debug",
        f"cmake --preset {v}-release",
        f"cmake --build --preset build-{v}-debug",
        f"cmake --build --preset install-{v}-debug",
        f"ctest --preset test-{v}-debug",
        f"cmake --build --preset build-{v}-release",
        f"cmake --build --preset install-{v}-release",
        f"ctest --preset test-{v}-release",
    ]


def test_a_multi_config_generator_configures_once() -> None:
    m = MULTI.name
    assert _words(RUN, (DEBUG, RELEASE), multi=True) == [
        f"cmake --preset {m}",
        f"cmake --build --preset build-{m}-debug",
        f"cmake --build --preset build-{m}-release",
        f"cmake --build --preset install-{m}-debug",
        f"cmake --build --preset install-{m}-release",
        f"ctest --preset test-{m}-debug",
        f"ctest --preset test-{m}-release",
    ]
    assert _words(BUILD, (DEBUG, RELEASE), multi=True) == [
        f"cmake --preset {m}",
        f"cmake --build --preset build-{m}-debug",
        f"cmake --build --preset build-{m}-release",
    ]


def test_settings() -> None:
    assert dict(_one(_build()).settings()) == {
        "source": "checkout 'fmt' (fmt)",
        "variant": NINJA.name,
        "configurations": "debug, release",
        "order": "by-phase",
        "configure": f"{NINJA.name}-debug, {NINJA.name}-release",
        "build": f"build/{NINJA.name}/fmt/debug, build/{NINJA.name}/fmt/release",
        "install": f"install/{NINJA.name}/fmt",
    }
