from pathlib import Path, PurePosixPath

from csorchestrator.backends.backend import RunInfo
from csorchestrator.backends.github import GitHubBackend
from csorchestrator.backends.github_cscmake import GitHubCsCMakeCode, cscmake_fragment
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.claims import ClaimTable
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.cscmake_build import (
    FRESH,
    RUN,
    THE_PROJECT,
    BuildOrder,
    CsCMakeBuild,
    FromCheckout,
    name_sources,
)
from csorchestrator.domain.plan import Plan, make_plan
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Action
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE

LINUX = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
XCODE = cscmake.variant(Host.MACOS, OsVersion.MACOS_15, Architecture.ARM64, Compiler.APPLE_CLANG, Generator.XCODE)
FMT = Checkout(id="fmt", url="git@github.com:cscosine/fmt.git", ref="main", folder=PurePosixPath("src/fmt"))


def _fragment(
    build: CsCMakeBuild, action: Action, configurations: tuple[Configuration, ...]
) -> tuple[Result[None], list[object]]:
    steps = name_sources((FMT, build), "app")
    plan = make_plan(steps, ALL).value
    assert plan is not None
    info = RunInfo(
        run_id="r",
        plan=plan if plan else Plan(profile=ALL, entries=()),
        workspace=Path("unused"),
        token=CancellationToken(),
        publish=lambda event: None,
        claims=ClaimTable(),
    )
    named = next(s for s in steps if isinstance(s, CsCMakeBuild))
    run = GitHubBackend().begin(info)
    result = cscmake_fragment(named, run.context(named, action, configurations))
    return result, [s for f in run.fragments for s in f.workflow_steps]


def test_a_build_is_a_workflow_step_per_command_in_its_checkout() -> None:
    build = cscmake.build(id="build/fmt", source=FromCheckout("fmt"), variant=LINUX, configurations=(DEBUG, RELEASE))
    result, steps = _fragment(build, RUN, (DEBUG,))
    v = LINUX.name
    common = {"shell": "bash", "working-directory": "_csw/src/fmt"}
    assert result.ok and steps == [
        {"name": "build/fmt: configure debug", **common, "run": f"cmake --preset {v}-debug"},
        {"name": "build/fmt: build debug", **common, "run": f"cmake --build --preset build-{v}-debug"},
        {"name": "build/fmt: install debug", **common, "run": f"cmake --build --preset install-{v}-debug"},
        {"name": "build/fmt: test debug", **common, "run": f"ctest --preset test-{v}-debug"},
    ]


def test_a_multi_config_build_configures_once_then_goes_phase_by_phase() -> None:
    build = cscmake.build(id="build/fmt", source=FromCheckout("fmt"), variant=XCODE, configurations=(DEBUG, RELEASE))
    result, steps = _fragment(build, RUN, (DEBUG, RELEASE))
    assert result.ok and [s["name"] for s in steps] == [  # type: ignore[index]
        "build/fmt: configure",
        "build/fmt: build debug",
        "build/fmt: build release",
        "build/fmt: install debug",
        "build/fmt: install release",
        "build/fmt: test debug",
        "build/fmt: test release",
    ]


def test_a_build_by_configuration_is_in_its_order_in_the_workflow() -> None:
    build = cscmake.build(
        id="build/fmt",
        source=FromCheckout("fmt"),
        variant=LINUX,
        configurations=(DEBUG, RELEASE),
        order=BuildOrder.BY_CONFIGURATION,
    )
    result, steps = _fragment(build, RUN, (DEBUG, RELEASE))
    assert result.ok and [s["name"] for s in steps][2:] == [  # type: ignore[index]
        "build/fmt: build debug",
        "build/fmt: install debug",
        "build/fmt: test debug",
        "build/fmt: build release",
        "build/fmt: install release",
        "build/fmt: test release",
    ]


def test_the_project_is_built_in_the_jobs_folder() -> None:
    build = cscmake.build(id="build/app", source=THE_PROJECT, variant=LINUX, configurations=(DEBUG,))
    result, steps = _fragment(build, RUN, (DEBUG,))
    assert result.ok and {s["working-directory"] for s in steps} == {"."}  # type: ignore[index]


def test_a_developers_action_fails_in_a_workflow() -> None:
    build = cscmake.build(id="build/fmt", source=FromCheckout("fmt"), variant=LINUX, configurations=(DEBUG,))
    result, steps = _fragment(build, FRESH, (DEBUG,))
    assert [d.code for d in result.errors] == [GitHubCsCMakeCode.LOCAL_ONLY] and steps == []
