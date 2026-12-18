"""The step of a consumer as a generated workflow's command and on a developer's machine."""

import json
import re
import shlex
from pathlib import Path, PurePosixPath

import pytest

from csorchestrator.api.project import Project, StandardProfile, standard_profiles
from csorchestrator.application.generate import generate_github
from csorchestrator.application.session import Session
from csorchestrator.backends.consumer import consumer_work
from csorchestrator.ci.command_line import PROVIDERS, work_of
from csorchestrator.ci.consumer_work import ConsumerWork, OwnPackage
from csorchestrator.domain.consumer_step import ConsumerStep, ConsumerStepCode
from csorchestrator.domain.cscmake_build import name_sources
from csorchestrator.domain.plan import Plan, make_plan
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.profile import ALL, Profile
from csorchestrator.domain.release import Where
from csorchestrator.domain.scope import Variant
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE, CsCMake
from tests.backends.test_local_release import CLANG, LINUX

WINDOWS = cscmake.variant(
    Host.WINDOWS, OsVersion.WINDOWS_10, Architecture.X64, Compiler.MSVC, Generator.VISUAL_STUDIO_2022
)
SETUP = '{"version": 10, "include": ["${sourceDir}/_csw/src/csCMake/presets/layout/%s.json"]}'


def _project(*variants: Variant, in_project: bool = False) -> Project:
    p = Project("libs", variants=variants, git="https://github.com/org", version="1.2.0")
    cs_cmake = p.repo("csCMake", ref="v2.0.0")
    tpbl = p.provider("tpbl", version="1.0.0")
    fmt = p.repo("fmt", ref="main").build(CsCMake(DEBUG, RELEASE)).publish().system(apt=["zlib1g-dev"])
    sample = p.consumer(
        "fmt-sample", folder=p.folder("samples/fmt") if in_project else fmt.folder("sample"), checkouts=[cs_cmake]
    )
    sample.build(CsCMake(RELEASE)).depends_on(fmt, tpbl["catch2"])
    sample.deployment("sample").smoke("bin/sample")
    return p


def _plan(p: Project, profile: Profile = ALL) -> Plan:
    plan = make_plan(name_sources(p.steps(), "libs"), profile).value
    assert plan is not None
    return plan


def _in(plan: Plan, variant: Variant) -> ConsumerStep:
    return next(e.step for e in plan.entries if isinstance(e.step, ConsumerStep) and e.step.variant == variant)


def test_its_work_on_a_developers_machine(tmp_path: Path) -> None:
    plan = _plan(_project(LINUX), ALL.for_workflow())
    work = consumer_work(_in(plan, LINUX), plan, tmp_path / "ws", tmp_path, Where.LOCAL).value
    assert work is not None
    installed = tmp_path / "ws/install" / LINUX.name / "fmt"
    assert work.source == tmp_path / "ws/src/fmt/sample"
    assert work.checkouts == ((PurePosixPath("src/csCMake"), tmp_path / "ws/src/csCMake"),)
    assert work.packages == (OwnPackage("fmt", installed, tmp_path / "ws/release" / LINUX.name / "fmt"),)
    assert (work.compiler, work.apt, work.build) == (
        ("g++",),
        ("zlib1g-dev",),
        PurePosixPath("build", LINUX.name, "sample"),
    )
    assert [c[0] for c in work.commands] == ["cmake", "cmake", "cmake", "ctest"]  # configure, build, install, test
    smoke = next(x for x in standard_profiles() if x.name == StandardProfile.SMOKE)
    plan = _plan(_project(LINUX), smoke)  # no package made in this run: an archive there may be an old one
    again = consumer_work(_in(plan, LINUX), plan, tmp_path / "ws", tmp_path, Where.LOCAL).value
    assert again is not None and again.packages == (OwnPackage("fmt", installed),)


def test_in_a_generated_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One step for the variants of a kind of generator: what differs is in their matrix."""
    session = Session.open(_project(LINUX, CLANG, WINDOWS).recipe(), tmp_path, tmp_path / "ws").value
    assert session is not None
    generated = generate_github(session, "all", "1.1.0")
    assert generated.value is not None, generated.diagnostics
    build = generated.value.split("\n  release:\n")[0]
    names = re.findall(r"- name: \"?(.*consumer fmt-sample[^\"\n]*)", build)
    assert names == [
        "Build consumer fmt-sample on a clean machine (single-config)",
        "Build consumer fmt-sample on a clean machine (multi-config)",
        "Smoke test of consumer fmt-sample-sample, on another clean machine",
    ]
    assert build.index("Upload artifact") < build.index("Build consumer")
    assert "compiler: g++" in build and "compiler: clang" in build and "fmt_sample_apt: zlib1g-dev" in build
    assert build.count(" compiler: ") == 2  # no package of Windows

    (line, *_) = re.findall(r"run: (.*csorchestrator-ci consumer .*)", build)
    command = (json.loads(line) if line.startswith('"') else line).replace("${{ matrix.variant }}", LINUX.name)
    command = command.replace("${{ matrix.compiler }}", "g++").replace("${{ matrix.fmt_sample_apt }}", "zlib1g-dev")
    data = build.split("Build consumer")[1].split(f"{PROVIDERS}: |")[1].split("\n        run:")[0]
    monkeypatch.setenv(PROVIDERS, data)
    work = work_of(shlex.split(command)[1:]).value
    assert isinstance(work, ConsumerWork) and work.wanted is not None
    assert (work.compiler, work.apt, work.where) == (("g++",), ("zlib1g-dev",), Where.GITHUB)
    assert (work.source, work.root) == (PurePosixPath("_csw/src/fmt/sample"), PurePosixPath("."))
    assert work.packages[0].released == PurePosixPath("_csw/release", LINUX.name, "fmt")
    assert [(r.name, r.packages) for r in work.wanted.requests] == [("tpbl", ("catch2",))]


def test_a_folder_of_the_project_is_looked_at_before(tmp_path: Path) -> None:
    session = Session.open(_project(LINUX, in_project=True).recipe(), tmp_path, tmp_path / "ws").value
    assert session is not None
    sample = tmp_path / "samples/fmt"
    sample.mkdir(parents=True)

    def refused() -> str:
        (error,) = generate_github(session, "all", "1.1.0").errors
        assert error.code == ConsumerStepCode.LAYOUT
        return error.message

    assert "not a csCMake project" in refused()
    (sample / "csCMakeProjectSetup.json").write_text(SETUP % "src")
    assert "uses csCMake's 'src' layout: built alone it needs 'standalone'" in refused()
    (sample / "csCMakeProjectSetup.json").write_text(SETUP % "standalone")
    made = generate_github(session, "all", "1.1.0").value
    assert made is not None and "Checkout the project" in made and "--source samples/fmt" in made
