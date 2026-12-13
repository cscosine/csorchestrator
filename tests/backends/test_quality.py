"""The quality checks, on a developer's machine and on a runner, with a ``cmake``, a ``ctest`` and a ``clang-tidy`` of
this test: they write what they are asked and fail when told to."""

import io
import json
import os
import re
import sys
from pathlib import Path

import pytest

from csorchestrator.api.extension import BackendKind, make_backend
from csorchestrator.api.project import Project, ProjectError, StandardProfile, standard_profiles
from csorchestrator.backends.github_workflow import FromGit
from csorchestrator.ci.command_line import main, words, work_of
from csorchestrator.ci.quality_work import ERRORS_SHOWN, QualityCode, QualityWork
from csorchestrator.domain.cscmake_build import name_sources
from csorchestrator.domain.events import RunFinished, Status, StepFinished, StepOutput
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.profile import ALL, Profile
from csorchestrator.domain.quality import CHECKS_FILE, Check
from csorchestrator.domain.quality_step import QualityStep
from csorchestrator.domain.scope import Variant
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.executor import Executor
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, CsCMake
from tests.application.test_generated_release import _generate

POSIX = pytest.mark.skipif(sys.platform == "win32", reason="shell scripts in place of cmake; the checks are Linux's")


def _linux(os_version: OsVersion, compiler: Compiler) -> Variant:
    return cscmake.variant(Host.LINUX, os_version, Architecture.X64, compiler, Generator.NINJA_MULTI_CONFIG)


GCC = _linux(OsVersion.UBUNTU_24_04, Compiler.GCC)
CLANG_22 = _linux(OsVersion.UBUNTU_22_04, Compiler.CLANG)
CLANG = _linux(OsVersion.UBUNTU_24_04, Compiler.CLANG)
EVERY = (Check.TIDY, Check.COVERAGE, Check.SANITIZE)
QUALITY = next(p for p in standard_profiles() if p.name == StandardProfile.QUALITY)
PIN = '[project]\nname = "x"\n[project.optional-dependencies]\ndev = ["pytest>=9", "clang-tidy==20.1.0"]\n'


def _project(*variants: Variant, version: str | None = None, **checks: tuple[Check, ...]) -> Project:
    p = Project("app", variants=variants or (GCC, CLANG_22, CLANG), git="https://github.com/me", version=version)
    p.repo("csCMake", ref="v1.4.0")
    for name, asked in checks.items():
        repo = p.repo(name, ref="main").build(CsCMake(DEBUG, checks=asked))
        if version is not None:
            repo.publish()
    return p


def _steps(p: Project) -> list[QualityStep]:
    return [s for s in p.steps() if isinstance(s, QualityStep)]


def test_the_steps_of_a_project() -> None:
    """In every variant that can, one of them the workflow's; none for a repository that asks for none."""
    steps = _steps(_project(core=(Check.SANITIZE, Check.TIDY), lie=()))
    assert [(s.id, s.variant, s.in_workflow) for s in steps] == [
        ("quality/core", CLANG_22, False),
        ("quality/core", CLANG, True),
    ]
    assert steps[0].needs == ("build/core",) and steps[0].checks == (Check.TIDY, Check.SANITIZE)  # in their order
    assert [s.in_workflow for s in _steps(_project(GCC, CLANG_22, core=EVERY))] == [True]  # no 24.04: the first
    assert _steps(_project(GCC, core=())) == []
    with pytest.raises(ProjectError, match=r"quality checks asked \(core\), and no variant can run them"):
        _project(GCC, core=EVERY).steps()


def test_every_step_is_without_the_checks_on_a_developers_machine() -> None:
    steps = name_sources(_project(core=EVERY).steps(), "app")
    for profile, runs in ((ALL, 0), (QUALITY, 2), (ALL.for_workflow(), 2)):
        plan = make_plan(steps, profile).value
        assert plan is not None
        assert len([e for e in plan.selected if isinstance(e.step, QualityStep)]) == runs


class Machine:
    """The project, its workspace with ``core`` built in ``CLANG``, the tools."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, *has: Check, fails: str = "nothing") -> None:
        self.project, self.workspace = root / "project", root / "project" / "_csw"
        self.ran, self.tools = root / "ran.txt", root / "bin"
        self.source = self.workspace / "src" / "core"
        self.build = self.workspace / "build" / CLANG.name / "core"
        for folder in (self.source, self.build, self.tools):
            folder.mkdir(parents=True)
        (self.project / "pyproject.toml").write_text(PIN)
        self.says(*has)
        record = f'#!/bin/sh\necho "$(basename "$0") $*" >> "{self.ran}"\ncase "$*" in *{fails}*) exit 3;; esac\n'
        for name in ("cmake", "ctest"):
            self.tool(self.tools / name, record)
        self.clang_tidy(self.tools, "20.1.0")
        monkeypatch.setenv("PATH", f"{self.tools}{os.pathsep}/usr/bin{os.pathsep}/bin")
        monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
        monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    @staticmethod
    def tool(file: Path, text: str) -> None:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        file.chmod(0o755)

    def clang_tidy(self, folder: Path, version: str) -> None:
        self.tool(folder / "clang-tidy", f"#!/bin/sh\necho 'LLVM version {version}'\n")

    def says(self, *has: Check) -> None:
        checks = {c.value: {"configuration": "X"} for c in has}
        (self.build / CHECKS_FILE).write_text(json.dumps({"version": 1, "checks": checks}))

    def commands(self) -> list[str]:
        return self.ran.read_text().splitlines() if self.ran.is_file() else []

    def run(self, *checks: Check, profile: Profile = QUALITY) -> list[object]:
        steps = name_sources(_project(CLANG, core=checks).steps(), "app")
        plan, backend = make_plan(steps, profile).value, make_backend(BackendKind.LOCAL, ()).value
        assert plan is not None and backend is not None
        events: list[object] = []
        bus = EventBus()
        bus.subscribe(events.append)
        Executor(plan=plan, backend=backend, bus=bus, workspace=self.workspace, project=self.project).run()
        return events

    def work(self, *checks: Check) -> list[str]:
        work = QualityWork(
            repo="core",
            variant=CLANG.name,
            source=self.source,
            build=self.build,
            checks=checks,
            clang_tidy="20.1.0" if Check.TIDY in checks else None,
        )
        return words(work)[1:]


def _diagnostics(events: list[object]) -> list[tuple[object, str]]:
    found = [d for e in events if isinstance(e, StepFinished | RunFinished) for d in e.diagnostics]
    return [(d.code, d.message) for d in found]


@POSIX
def test_every_check_runs_even_when_one_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    machine = Machine(tmp_path, monkeypatch, *EVERY, fails="config-tidy")
    machine.clang_tidy(machine.project / ".venv/bin", "20.1.0")  # the project's, before the PATH's
    (machine.build / "tidy").mkdir()
    errors = [f"{machine.source}/a.cpp:{i}:1: error: bad [x]" for i in range(ERRORS_SHOWN + 2)]
    (machine.build / "tidy/findings.txt").write_text("\n".join([*errors, "b.cpp:1:1: warning: meh"]))
    (machine.build / "coverage/html").mkdir(parents=True)
    (machine.build / "coverage/html/index.html").write_text("")
    (machine.build / "coverage/summary.md").write_text("| lines | 97 % |\n")
    events = machine.run(*EVERY)
    v = CLANG.name
    assert machine.commands() == [
        f"cmake --preset {v} -DCSCMAKE_CLANG_TIDY={machine.project}/.venv/bin/clang-tidy",
        f"cmake --build --preset build-{v}-tidy",
        f"cmake --build --preset build-{v}-coverage",
        f"cmake --build --preset build-{v}-sanitize",
        f"ctest --preset test-{v}-sanitize",
    ]
    assert isinstance(events[-1], RunFinished) and events[-1].status is Status.FAILED
    assert _diagnostics(events) == [
        (QualityCode.FAILED, f"tidy: core: cmake --build --preset build-{v}-tidy failed"),
    ]
    said = [e.line for e in events if isinstance(e, StepOutput)]
    assert "❌ **tidy**: failed" in said and "✅ **sanitize**: passed" in said and "| lines | 97 % |" in said
    assert "a.cpp:0:1: error: bad [x]" in said and "2 more: in the output" in said
    assert said[-1] == f"coverage report: {machine.build}/coverage/html/index.html"


@POSIX
def test_a_check_the_project_does_not_have(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Asked: an error before any check runs. Not asked and there: a warning, the checks asked run."""
    machine = Machine(tmp_path, monkeypatch, Check.TIDY, Check.SANITIZE)
    events = machine.run(Check.COVERAGE, Check.SANITIZE)
    assert _diagnostics(events) == [
        (QualityCode.NOT_SUPPORTED, "core: coverage asked, but its build has no `Coverage` configuration"),
    ]
    assert machine.commands() == [f"cmake --preset {CLANG.name}"]
    events = machine.run(Check.SANITIZE)
    assert isinstance(events[-1], RunFinished) and events[-1].status is Status.SUCCESS
    assert _diagnostics(events) == [
        (QualityCode.NOT_ASKED, "core: its build has the check tidy, the recipe does not ask for it"),
    ]
    (machine.build / CHECKS_FILE).write_text("[]")
    assert [code for code, _ in _diagnostics(machine.run(Check.SANITIZE))] == [QualityCode.NO_CHECKS_FILE]


@POSIX
def test_clang_tidy_is_looked_for_before_anything_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    machine = Machine(tmp_path, monkeypatch, *EVERY)
    machine.clang_tidy(machine.tools, "14.0.0")
    (finished,) = [e for e in machine.run(*EVERY) if isinstance(e, RunFinished)]
    (problem,) = finished.diagnostics
    assert problem.code is QualityCode.CLANG_TIDY and problem.message.startswith("clang-tidy 20.1.0, the version the")
    venv = machine.project / ".venv"
    install = f"{venv}/bin/python -m pip install clang-tidy==20.1.0"
    assert problem.hint is not None and f"python3 -m venv {venv} && {install}" in problem.hint.splitlines()
    machine.tool(venv / "bin/python", "")
    (finished,) = [e for e in machine.run(*EVERY) if isinstance(e, RunFinished)]
    assert finished.diagnostics[0].hint is not None and install in finished.diagnostics[0].hint.splitlines()
    (machine.project / "pyproject.toml").write_text('[project]\nname = "x"\n')
    assert "pins no clang-tidy" in _diagnostics(machine.run(*EVERY))[0][1]
    assert machine.commands() == []
    assert _diagnostics(machine.run(Check.COVERAGE, Check.SANITIZE))[0][0] is QualityCode.NOT_ASKED  # not needed


@POSIX
def test_not_built_or_not_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    machine = Machine(tmp_path, monkeypatch, *EVERY, fails=f"--preset {CLANG.name}".replace(" ", "*"))
    assert [code for code, _ in _diagnostics(machine.run(Check.SANITIZE))] == [QualityCode.CONFIGURE]
    (machine.build / CHECKS_FILE).unlink()
    machine.build.rmdir()
    assert "core is not built" in _diagnostics(machine.run(Check.SANITIZE))[0][1]


@POSIX
def test_on_a_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The summary of the job, the warning on the run's page."""
    machine = Machine(tmp_path, monkeypatch, *EVERY)
    summary = tmp_path / "summary.md"
    summary.write_text("before\n")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    err = io.StringIO()
    assert main(machine.work(Check.TIDY, Check.SANITIZE), out=io.StringIO(), err=err) == 0
    assert "::warning::core: its build has the check coverage, the recipe does not ask for it" in err.getvalue()
    text = summary.read_text()
    assert text.startswith(f"before\n### core ({CLANG.name})\n") and "✅ **tidy**: passed" in text
    assert "⚠️ **core: its build has the check coverage" in text
    machine.clang_tidy(machine.tools, "18.0.0")
    assert main(machine.work(Check.TIDY), out=io.StringIO(), err=err) == 1
    assert QualityCode.CLANG_TIDY in err.getvalue()


def test_the_command_read_back() -> None:
    work = QualityWork(
        repo="core",
        variant="v",
        source=Path("_csw/src/core"),
        build=Path("b"),
        checks=EVERY,
        clang_tidy="20.1.0",
        tools=Path("t"),
    )
    read = work_of(words(work)[1:]).value
    assert isinstance(read, QualityWork) and words(read) == words(work)


def test_the_steps_of_a_generated_workflow(tmp_path: Path) -> None:
    (tmp_path / "project").mkdir()
    recipe = _project(version="1.0.0", core=EVERY, lie=(Check.SANITIZE,)).recipe(csorchestrator=FromGit("next"))
    refused = _generate(tmp_path, recipe)
    assert [d.code for d in refused.errors] == [QualityCode.CLANG_TIDY]  # no pin
    (tmp_path / "project/pyproject.toml").write_text(PIN)
    generated = _generate(tmp_path, recipe)
    assert generated.value is not None, generated.diagnostics
    steps = generated.value.split("\n      - name: ")
    names = [s.splitlines()[0].strip('"') for s in steps]
    start = names.index("Install clang-tidy 20.1.0")
    tidy, core, report, lie = steps[start : start + 4]
    assert "Upload artifact" in names[start - 1]  # after the variant's part of the release
    assert 'if: "${{ matrix.quality }}"' in tidy and "pip install clang-tidy==20.1.0" in tidy
    assert 'if: "${{ matrix.quality }}"' in core and "id: quality" in core
    assert "--checks tidy coverage sanitize --clang-tidy 20.1.0" in core
    after = "if: \"${{ matrix.quality && !cancelled() && steps.quality.outcome != 'skipped' }}\""
    assert after in report and "_csw/build/${{ matrix.variant }}/core/coverage/html" in report
    assert after in lie and "--clang-tidy" not in lie
    assert len(re.findall(r"^ +quality: ", generated.value, re.MULTILINE)) == 1  # in one variant's job
    assert 'pattern: "csv1-linux-ubuntu2*"' in generated.value or "pattern: csv1-linux-ubuntu2*" in generated.value


def test_the_checks_of_the_projects_own_source(tmp_path: Path) -> None:
    (tmp_path / "project").mkdir()
    p = _project(CLANG)
    p.self_repo().build(CsCMake(DEBUG, checks=(Check.SANITIZE,)))
    generated = _generate(tmp_path, p.recipe(csorchestrator=FromGit("next")))
    assert generated.value is not None, generated.diagnostics
    assert "--source . --build _csw/build/${{ matrix.variant }}/project --checks sanitize" in generated.value
    assert "Checkout the project" in generated.value and "clang-tidy" not in generated.value
