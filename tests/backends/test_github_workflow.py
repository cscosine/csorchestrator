"""The workflow from the fragments: the variants whose steps are the same (their id as the matrix's) one job with a
matrix, Linux first, the common steps (checkouts) in each, a runner's setup where its entry says; the triggers; a
variant GitHub cannot run is an error."""

import os
import subprocess
from pathlib import Path

import pytest

from csorchestrator.backends.github import TAG_JOB, Fragment, JobKind, RunnerNeed, matrix_field
from csorchestrator.backends.github_workflow import (
    COMMON_JOB,
    JOB,
    MATRIX_VARIANT,
    PROMOTE_JOB,
    PUBLISH_JOB,
    RELEASE_JOB,
    SETUP_MSVC,
    THE_PROJECT,
    FromGit,
    FromTheProject,
    GitHubWorkflowCode,
    Runner,
    Setup,
    Triggers,
    assemble,
    requirement,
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


def test_a_matrix_field_of_a_fragment_folds_its_steps() -> None:
    """The same step with another value in two of three variants: one step, run where the field is set; the others'
    own one where it is not."""

    def part(variant: Variant, value: str) -> Fragment:
        step = {"run": f"package {matrix_field('headers')}"}
        return Fragment(
            step=StepKey("p", PerVariant(variant)), action="run", workflow_steps=(step,), matrix={"headers": value}
        )

    fragments = [part(LINUX, "linux"), part(MACOS, "macos"), _fragment("other", LINUX_ARM)]
    job = _jobs(assemble("demo", fragments).value)[JOB]
    steps, strategy = job["steps"], job["strategy"]
    assert isinstance(steps, list) and isinstance(strategy, dict)
    assert [(s["run"], s["if"]) for s in steps] == [
        ("package ${{ matrix.headers }}", "${{ matrix.headers }}"),
        ("other", "${{ !matrix.headers }}"),
    ]
    entries = {e["variant"]: e.get("headers") for e in strategy["matrix"]["include"]}
    assert entries == {LINUX.name: "linux", MACOS.name: "macos", LINUX_ARM.name: None}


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


def test_the_csorchestrator_a_workflow_installs() -> None:
    """The recipe's, else the released one that generates; one not released has no tag."""
    git = "csorchestrator @ git+https://github.com/cscosine/csorchestrator.git@"
    assert requirement(FromGit("next"), "1.0.0.dev0").value == git + "next"
    assert requirement(FromTheProject(), "1.0.0.dev0").value == "."
    assert requirement(None, "1.2.0").value == git + "v1.2.0"
    assert requirement(None, "1.2.0rc3").value == git + "v1.2.0-rc3"
    assert [d.code for d in requirement(None, "1.0.0.dev0").diagnostics] == [GitHubWorkflowCode.NOT_RELEASED]


def test_csorchestrator_installed_before_its_first_step_and_the_release_job_last() -> None:
    needs = frozenset({RunnerNeed.CSORCHESTRATOR})
    own = [
        Fragment(step=StepKey(name, PerVariant(LINUX)), action="run", workflow_steps=({"run": name},), needs=needs)
        for name in ("package", "record")
    ]
    release = Fragment(
        step=StepKey("release"), action="run", workflow_steps=({"run": "release"},), needs=needs, job=JobKind.RELEASE
    )
    fragments = [_fragment("checkout", None), _fragment("build", LINUX), *own, release]
    jobs = _jobs(assemble("demo", fragments, installed=THE_PROJECT).value)

    def what(job: str) -> list[object]:
        steps = jobs[job]["steps"]
        assert isinstance(steps, list)
        return [s.get("name", s.get("run")) for s in steps]

    setup = ["Set up Python", "Install csorchestrator (the project's)"]
    assert what(JOB) == [
        "Checkout the project",
        "checkout",
        "build",
        *setup,
        "package",
        "record",
    ]  # ".": the project's own
    assert what(RELEASE_JOB) == ["Checkout the project", *setup, "release"] and jobs[RELEASE_JOB]["needs"] == [JOB]
    jobs = _jobs(assemble("demo", fragments, installed="csorchestrator @ git+https://x@v1").value)
    setup[1] = "Install csorchestrator (v1)"
    assert what(JOB) == ["checkout", "build", *setup, "package", "record"]  # a released one: no need of the project
    assert what(RELEASE_JOB) == [*setup, "release"]


def _publishing() -> list[Fragment]:
    def one(job: JobKind) -> Fragment:
        return Fragment(
            step=StepKey("release"), action="run", workflow_steps=({"run": job.value},), job=job, tag="v1.2.0"
        )

    return [_fragment("build", LINUX), one(JobKind.RELEASE), one(JobKind.PUBLISH), one(JobKind.PROMOTE)]


def test_a_release_published_by_its_tags_only() -> None:
    """A candidate's: built, then published; the final's: promoted, nothing built."""
    workflow = assemble("demo", _publishing(), Triggers(("main",), ("x.yml",))).value
    assert workflow is not None
    assert workflow["on"] == {
        "push": {"branches": ["main"], "paths": ["x.yml"], "tags": ["v*"]},
        "workflow_dispatch": {},
    }
    assert workflow["permissions"] == {"contents": "read"}
    jobs = _jobs(workflow)
    assert list(jobs) == [TAG_JOB, JOB, RELEASE_JOB, PUBLISH_JOB, PROMOTE_JOB]
    assert [job for job, what in jobs.items() if "permissions" in what] == [PUBLISH_JOB, PROMOTE_JOB]
    assert jobs[PUBLISH_JOB]["permissions"] == jobs[PROMOTE_JOB]["permissions"] == {"contents": "write"}
    conditions = {job: (what.get("needs"), what.get("if")) for job, what in jobs.items()}
    assert conditions == {
        TAG_JOB: (None, None),
        JOB: ([TAG_JOB], "needs.tag.outputs.kind != 'final'"),
        RELEASE_JOB: ([JOB], None),  # skipped with the builds
        PUBLISH_JOB: ([TAG_JOB, JOB, RELEASE_JOB], "needs.tag.outputs.kind == 'candidate'"),
        PROMOTE_JOB: ([TAG_JOB], "needs.tag.outputs.kind == 'final'"),
    }
    kept = assemble("demo", _publishing(), Triggers(release_tag=False)).value
    assert kept is not None and kept["on"] == {"workflow_dispatch": {}} and list(_jobs(kept)) == [JOB, RELEASE_JOB]


@pytest.mark.skipif(os.name == "nt", reason="the job runs on Linux")
@pytest.mark.parametrize(
    ("kind", "name", "found"),
    [
        ("branch", "main", "build"),
        ("branch", "v9.9.9", "build"),
        ("tag", "v1.2.0", "final"),
        ("tag", "v1.2.0-rc1", "candidate"),
        ("tag", "v1.2.0-rc12", "candidate"),
        *(("tag", f"v{wrong}", None) for wrong in ("1.3.0", "1.2.0-rc0", "1.2.0-rc", "1.2.0-rc1x", "1.2.01", "1x2.0")),
    ],
)
def test_what_a_run_is_for(tmp_path: Path, kind: str, name: str, found: str | None) -> None:
    """The check itself, as bash runs it: a wrong tag stops the run, and says the right ones."""
    workflow = assemble("demo", _publishing()).value
    assert workflow is not None
    steps = _jobs(workflow)[TAG_JOB]["steps"]
    assert isinstance(steps, list)
    (step,) = steps
    output = tmp_path / "output"
    output.touch()
    env = {**os.environ, **step["env"], "GITHUB_REF_TYPE": kind, "GITHUB_REF_NAME": name, "GITHUB_OUTPUT": str(output)}
    done = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=False)
    if found is None:
        assert done.returncode == 1 and not output.read_text()
        assert done.stdout == (
            f"::error::tag {name}: the project's version is 1.2.0, its tags v1.2.0-rc1, -rc2... and v1.2.0\n"
        )
    else:
        assert done.returncode == 0 and output.read_text() == f"kind={found}\nversion={name.removeprefix('v')}\n"
