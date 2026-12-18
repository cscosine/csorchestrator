"""A build by the recipe's own commands: run here for real (a small Python "build system"), and as workflow steps run
by bash."""

import json
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from csorchestrator.api.extension import BackendKind, make_backend
from csorchestrator.api.project import Project
from csorchestrator.application.generate import generate_github
from csorchestrator.application.session import Session
from csorchestrator.backends.command_build import CommandRunCode
from csorchestrator.backends.github_workflow import FromGit
from csorchestrator.domain.command_build import BUILD, INSTALL, BuildCommand, CommandBuild, CommandBuildCode
from csorchestrator.domain.cscmake_build import CONFIGURE, DELETE_BUILD, name_sources
from csorchestrator.domain.events import RunFinished, Status, StepFinished
from csorchestrator.domain.package import Use
from csorchestrator.domain.packaging import DeploymentStep
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.platform import Host
from csorchestrator.domain.profile import NamedActions, Profile, Selection, StepTarget
from csorchestrator.domain.release import is_prerelease
from csorchestrator.domain.scope import Variant
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.executor import Executor
from csorchestrator.toolbox.commands import Commands, build, configure, install, prepare
from csorchestrator.toolbox.commands import test as run_tests
from csorchestrator.toolbox.cscmake import BuildFolders, short_name
from tests.backends.test_local_release import CLANG, LINUX

TOOL = """
import pathlib, sys
said, *words = sys.argv[1:]
print(said, pathlib.Path.cwd().name, *words)
if said == "prepare":
    pathlib.Path("prepared").touch()
if said == "configure":
    assert pathlib.Path(words[0], "prepared").is_file()
    pathlib.Path("prefix").write_text(words[1].removeprefix("--prefix="))
if said == "install":
    folder = pathlib.Path(pathlib.Path("prefix").read_text(), "lib/cmake")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "qtTargets-release.cmake").touch()
"""
CHECK = """
import pathlib, sys
print("checked", *(p.name for p in pathlib.Path(sys.argv[1]).rglob("*.cmake")))
"""
PYTHON = Path(sys.executable).as_posix()


def _commands(variant: Variant) -> list[BuildCommand]:
    tool = (PYTHON, "{source}/tool.py")
    return [
        prepare(*tool, "prepare", "a b", "$HOME"),
        configure(*tool, "configure", "{source}", "--prefix={install}"),
        build(*tool, "build"),
        install(*tool, "install"),
        run_tests(PYTHON, "{project}/check.py", "{install}"),
    ]


def _project(folders: BuildFolders = BuildFolders.LONG) -> Project:
    p = Project("csqt", variants=(LINUX, CLANG), git="https://github.com/org", version="6.0.0-cs.1")
    qt = p.repo("qt", ref="v6.0.0").build(Commands(_commands, folders=folders)).publish(version="6.0.0")
    qt.system(apt=["gperf"], use=Use.BUILD_ONLY)
    return p


def _run(workspace: Path, *actions: str) -> tuple[Status, list[str], list[str]]:
    """The status, the codes and the output of ``actions`` of the build in ``LINUX``."""
    steps = [s for s in name_sources(_project().steps(), "csqt") if s.id in ("qt", "build/qt")]
    steps = [s for s in steps if getattr(s.scope, "variant", LINUX) == LINUX]
    steps = [s if s.id == "qt" else _without_system(s) for s in steps]
    profile = Profile(name="p", selections=(Selection(target=StepTarget("build/qt"), actions=NamedActions(actions)),))
    plan = make_plan(steps, profile)
    assert plan.value is not None, plan.errors
    backend = make_backend(BackendKind.LOCAL, ()).value
    assert backend is not None
    events: list[object] = []
    bus = EventBus()
    bus.subscribe(events.append)
    Executor(plan=plan.value, backend=backend, bus=bus, workspace=workspace, project=workspace.parent / "project").run()
    finished = events[-1]
    assert isinstance(finished, RunFinished)
    codes = [str(d.code) for e in events if isinstance(e, StepFinished) for d in e.diagnostics]
    codes += [str(d.code) for d in finished.diagnostics]
    return finished.status, codes, [str(getattr(e, "line", "")) for e in events if hasattr(e, "line")]


def _without_system(step: object) -> CommandBuild:
    from dataclasses import replace  # noqa: PLC0415

    assert isinstance(step, CommandBuild)
    return replace(step, needs=("qt",))


def _workspace(tmp_path: Path) -> Path:
    source = tmp_path / "ws/src/qt"
    source.mkdir(parents=True)
    (source / "tool.py").write_text(TOOL)
    (tmp_path / "project").mkdir(exist_ok=True)
    (tmp_path / "project/check.py").write_text(CHECK)
    return tmp_path / "ws"


def test_the_commands_run_in_their_folders(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    status, codes, lines = _run(workspace, "run")
    assert status is Status.SUCCESS, codes
    assert "prepare qt a b $HOME" in lines and "build release" in lines  # as they are: no shell
    installed = workspace / "install" / LINUX.name / "qt/lib/cmake/qtTargets-release.cmake"
    assert installed.is_file() and "checked qtTargets-release.cmake" in lines


def test_an_action_runs_its_commands(tmp_path: Path) -> None:
    """The configure first in a new build folder only."""
    workspace = _workspace(tmp_path)

    def said(action: str) -> list[str]:
        status, codes, lines = _run(workspace, action)
        assert status is Status.SUCCESS, codes
        return [line.split()[0] for line in lines if line.split()[0] in ("prepare", "configure", "build", "install")]

    assert said(BUILD.name) == ["prepare", "configure", "build"]
    assert said(BUILD.name) == ["build"]
    assert said(INSTALL.name) == ["build", "install"]
    assert said(CONFIGURE.name) == ["prepare", "configure"]
    folder = workspace / "build" / LINUX.name / "qt/release"
    assert folder.is_dir() and said(DELETE_BUILD.name) == [] and not folder.exists()
    assert (workspace / "install" / LINUX.name / "qt").is_dir()


def test_a_command_that_fails_stops_the_build(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    (workspace / "src/qt/tool.py").write_text("import sys; print(sys.argv[1]); sys.exit(sys.argv[1] == 'configure')")
    status, codes, lines = _run(workspace, "run")
    assert status is Status.FAILED and codes == ["process.exit"] and "build" not in lines
    shutil.rmtree(workspace / "src")
    assert _run(workspace, "run")[1] == [CommandRunCode.SOURCE]


def _one(of: Sequence[BuildCommand]) -> list[str]:
    p = Project("csqt", variants=(LINUX,), git="https://github.com/org")
    p.repo("qt", ref="main").build(Commands(lambda variant: of))
    profile = Profile(name="p", selections=(Selection(target=StepTarget("build/qt")),))
    made = make_plan(name_sources(p.steps(), "csqt"), profile)
    if made.value is None:
        return [d.code for d in made.errors]
    backend = make_backend(BackendKind.LOCAL, ()).value
    assert backend is not None
    events: list[object] = []
    bus = EventBus()
    bus.subscribe(events.append)
    Executor(plan=made.value, backend=backend, bus=bus, workspace=Path("unused")).run()
    return [d.code for d in getattr(events[-1], "diagnostics", ())]


def test_a_mistake_is_found_before_the_run() -> None:
    assert _one([]) == _one([build()]) == [CommandBuildCode.EMPTY]
    assert CommandRunCode.TOOL in _one([build("no-such-program"), run_tests("{build}/mine")])


@pytest.mark.skipif(sys.platform == "win32", reason="bash")
def test_the_workflow_steps_do_the_same(tmp_path: Path) -> None:
    """Each run by bash with ``GITHUB_WORKSPACE``, written as on Windows; the same steps for every variant, the short
    name in the matrix."""
    recipe = _project(BuildFolders.SHORT).recipe(csorchestrator=FromGit("next"), free_disk_space=True)
    (tmp_path / "project").mkdir()
    session = Session.open(recipe, tmp_path / "project", tmp_path / "other").value
    assert session is not None
    made = generate_github(session, "all", "1.0.0")
    assert made.value is not None, made.diagnostics
    job = made.value.split("\n  release:\n")[0]
    assert "Checkout the project" in job  # for its script
    assert job.index("Free disk space (Linux)") < job.index("Free disk space (macOS)") < job.index("qt: prepare")
    assert [
        job.count(f"name: 'qt: {phase}'") + job.count(f'name: "qt: {phase}"') for phase in ("configure", "build")
    ] == [1, 1]
    assert LINUX.platform is not None and f"short: {short_name(LINUX.platform)}" in job

    runner = tmp_path / "a runner"
    shutil.copytree(_workspace(tmp_path), runner / "_csw")
    shutil.copy(tmp_path / "project/check.py", runner)
    steps = re.split(r"\n      - ", job)
    ran = []
    for step in (s for s in steps if re.match(r"name: [\"']qt: ", s)):
        body = step.split("run: |\n")[1]
        script = "\n".join(line.strip() for line in body.splitlines())
        script = script.replace("${{ matrix.variant }}", LINUX.name).replace("${{ matrix.short }}", "v1")
        done = subprocess.run(
            ["bash", "-eo", "pipefail", "-c", script],
            cwd=runner, env={"GITHUB_WORKSPACE": str(runner).replace("/", "\\"), "PATH": "/usr/bin:/bin"},
            capture_output=True, text=True,
        )  # fmt: skip
        assert done.returncode == 0, done.stderr
        ran.append(done.stdout.split()[0])
        if ran == ["prepare"]:
            assert done.stdout == "prepare qt a b $HOME\n"
    assert ran == ["prepare", "configure", "build", "install", "checked"]
    assert (runner / "_csw/build/v1/qt/release/prefix").is_file()
    assert (runner / "_csw/install" / LINUX.name / "qt/lib/cmake/qtTargets-release.cmake").is_file()


def test_a_command_of_each_system() -> None:
    def of(variant: Variant) -> list[BuildCommand]:
        windows = variant.platform is not None and variant.platform.host is Host.WINDOWS
        return [configure("{source}/configure" + (".bat" if windows else ""))]

    p = Project("csqt", variants=(LINUX,), git="https://github.com/org")
    p.repo("qt", ref="main").build(Commands(of))
    (step,) = (s for s in p.steps() if isinstance(s, CommandBuild))
    assert step.commands[0].words == ("{source}/configure",)
    assert json.dumps(dict(step.settings()))  # texts


@pytest.mark.parametrize(
    ("version", "before"),
    [("1.2.0", False), ("1.2.0-rc1", True), ("1.2.0-test", True), ("6.12.0-cs.1", False), ("6.12.0-cs.1-rc2", True)],
)
def test_a_build_level_is_not_a_prerelease(version: str, before: bool) -> None:
    assert is_prerelease(version) is before


def test_commands_that_run_cscmake_make_a_deployment() -> None:
    """The deployment's step reads the build folder, as a csCMake build's."""
    p = Project("app", variants=(LINUX,), git="https://github.com/org", version="1")
    p.repo("tool", ref="main").build(Commands(_commands)).deployment("window")
    steps = name_sources(p.recipe().steps, "app")
    command = next(s for s in steps if isinstance(s, CommandBuild))
    deployment = next(s for s in steps if isinstance(s, DeploymentStep))
    assert deployment.validate_against(steps) == ()
    deploys = command.deploys()
    assert deploys is not None and deploys.folder == command.build_folder
    assert deploys.configurations == command.configurations()
