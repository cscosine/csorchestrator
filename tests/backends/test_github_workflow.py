"""The workflow from the fragments: the variants whose steps are the same (their id as the matrix's) one job with a
matrix, Linux first, the common steps (checkouts) in each, a runner's setup where its entry says; the triggers; a
variant GitHub cannot run is an error."""

from csorchestrator.backends.github import Fragment
from csorchestrator.backends.github_workflow import (
    COMMON_JOB,
    JOB,
    MATRIX_VARIANT,
    SETUP_MSVC,
    GitHubWorkflowCode,
    Runner,
    Setup,
    Triggers,
    assemble,
    runner_for,
)
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.platform import Architecture, Compiler, CompilerVersion, Generator, Host, OsVersion
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.toolbox import cscmake

LINUX = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
LINUX_ARM = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_22_04, Architecture.ARM64, Compiler.CLANG, Generator.NINJA)
MACOS = cscmake.variant(Host.MACOS, OsVersion.MACOS_15, Architecture.ARM64, Compiler.APPLE_CLANG, Generator.XCODE)
MACOS_X64 = cscmake.variant(Host.MACOS, OsVersion.MACOS_15, Architecture.X64, Compiler.APPLE_CLANG, Generator.NINJA)
VS2026 = cscmake.variant(
    Host.WINDOWS, OsVersion.WINDOWS_10, Architecture.X64, Compiler.MSVC, Generator.VISUAL_STUDIO_2026
)
NINJA_2022 = cscmake.variant(
    Host.WINDOWS,
    OsVersion.WINDOWS_10,
    Architecture.X64,
    Compiler.MSVC,
    Generator.NINJA,
    compiler_version=CompilerVersion.MSVC_2022,
)
NINJA_ANY = cscmake.variant(Host.WINDOWS, OsVersion.WINDOWS_10, Architecture.X64, Compiler.MSVC, Generator.NINJA)


def test_the_runner_of_each_platform() -> None:
    def label(variant: Variant) -> str | None:
        assert variant.platform is not None
        runner = runner_for(variant.platform)
        return None if runner is None else runner.label

    assert [label(v) for v in (LINUX, LINUX_ARM, MACOS, VS2026)] == [
        "ubuntu-24.04",
        "ubuntu-22.04-arm",
        "macos-15",
        "windows-2025-vs2026",
    ]
    assert NINJA_2022.platform is not None
    assert runner_for(NINJA_2022.platform) == Runner("windows-2022", frozenset({Setup.MSVC}))
    assert label(MACOS_X64) is None and label(NINJA_ANY) is None  # no hosted image; a Ninja build needs its VS
    # an Orin's variants: built (and tested) on the arm64 image of their Ubuntu, a machine with the same instructions
    assert [label(v) for v in cscmake.orin_variants()] == [
        "ubuntu-22.04-arm",
        "ubuntu-22.04-arm",
        "ubuntu-24.04-arm",
        "ubuntu-24.04-arm",
    ]


def _fragment(step: str, variant: Variant | None, run: str = "") -> Fragment:
    key = StepKey(step) if variant is None else StepKey(step, PerVariant(variant))
    command = run or step
    return Fragment(
        step=key, action="run", workflow_steps=({"run": command.replace("{v}", variant.name if variant else "")},)
    )


def _jobs(workflow: dict[str, object] | None) -> dict[str, dict[str, object]]:
    assert workflow is not None
    jobs = workflow["jobs"]
    assert isinstance(jobs, dict)
    return jobs


def test_one_matrix_job_the_steps_not_every_variant_has_under_a_condition() -> None:
    fragments = [
        _fragment("checkout", None),
        *(_fragment("build", v, "cmake --preset {v}-debug") for v in (NINJA_2022, LINUX)),
        _fragment("build", MACOS, "cmake --preset {v}"),  # multi-config: configured once
        *(_fragment("test", v, "ctest --preset test-{v}-debug") for v in (NINJA_2022, LINUX, MACOS)),
    ]
    jobs = _jobs(assemble("demo", fragments).value)
    assert list(jobs) == [JOB]
    job = jobs[JOB]
    assert job["runs-on"] == "${{ matrix.runner }}" and job["name"] == MATRIX_VARIANT
    assert job["strategy"] == {
        "fail-fast": False,
        "matrix": {
            "include": [  # Linux first
                {"variant": LINUX.name, "runner": "ubuntu-24.04", "multi_config": False, "msvc": False},
                {"variant": MACOS.name, "runner": "macos-15", "multi_config": True, "msvc": False},
                {"variant": NINJA_2022.name, "runner": "windows-2022", "multi_config": False, "msvc": True},
            ]
        },
    }
    steps = job["steps"]
    assert isinstance(steps, list)
    assert steps[0]["uses"] == SETUP_MSVC and steps[0]["if"] == "${{ matrix.msvc }}"
    assert [(s["run"], s.get("if")) for s in steps[1:]] == [
        ("checkout", None),
        (f"cmake --preset {MATRIX_VARIANT}-debug", "${{ !matrix.multi_config }}"),
        (f"cmake --preset {MATRIX_VARIANT}", "${{ matrix.multi_config }}"),
        (f"ctest --preset test-{MATRIX_VARIANT}-debug", None),  # shared
    ]


def test_a_step_of_some_variants_runs_on_those_by_name() -> None:
    """Two single-config variants, one with a step more: the generator's kind does not say which."""
    fragments = [_fragment("build", v) for v in (LINUX, NINJA_2022)] + [_fragment("extra", LINUX)]
    steps = _jobs(assemble("demo", fragments).value)[JOB]["steps"]
    assert isinstance(steps, list)
    assert [s.get("if") for s in steps] == [
        "${{ matrix.msvc }}",
        None,
        f"${{{{ contains(fromJSON('[\"{LINUX.name}\"]'), matrix.variant) }}}}",
    ]


def test_the_triggers() -> None:
    assert assemble("demo", []).value["on"] == {"workflow_dispatch": {}}  # type: ignore[index]
    triggers = Triggers(branches=("main",), paths=("x.yml",), schedule="0 3 * * 1")
    assert triggers.on() == {
        "push": {"branches": ["main"], "paths": ["x.yml"]},
        "schedule": [{"cron": "0 3 * * 1"}],
        "workflow_dispatch": {},
    }


def test_without_variants_one_job_and_no_runner_an_error() -> None:
    assert list(_jobs(assemble("demo", [_fragment("checkout", None)]).value)) == [COMMON_JOB]
    refused = assemble("demo", [_fragment("build", MACOS_X64), _fragment("build", Variant("bare"))])
    assert refused.value is None
    assert [d.code for d in refused.diagnostics] == [GitHubWorkflowCode.NO_RUNNER, GitHubWorkflowCode.NO_PLATFORM]
