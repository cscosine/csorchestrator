"""The smoke tests of a deployment: what the recipe says, the program started from its archive (a shell script here),
its checks, on a developer's machine and as a generated workflow's command."""

import io
import json
import os
import re
import shlex
import shutil
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from csorchestrator.api.extension import BackendKind, make_backend
from csorchestrator.api.project import DeploymentOf, Project, ProjectError, StandardProfile, standard_profiles
from csorchestrator.application.generate import generate_github
from csorchestrator.application.session import Session
from csorchestrator.backends.smoke import smoke_work
from csorchestrator.ci import mesa
from csorchestrator.ci import smoke_work as smoke
from csorchestrator.ci.command_line import SUMMARY, main, words
from csorchestrator.ci.deployment_work import DeploymentWork, make_deployment
from csorchestrator.ci.smoke_work import SmokeCode, SmokeWork, clean_environment, make_smoke, system_requirements
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Deployment
from csorchestrator.domain.plan import Plan, make_plan
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.release import Where
from csorchestrator.domain.result import Result
from csorchestrator.domain.smoke import Assessor
from csorchestrator.domain.smoke_step import SmokeStep
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.executor import Executor
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import RELEASE, CsCMake
from csorchestrator.toolbox.smoke import (
    apt,
    display,
    env,
    file_written,
    files,
    opengl,
    output_has,
    qt_gui,
    runner_env,
    software_opengl,
)
from tests.backends.test_local_release import CLANG, LINUX
from tests.ci.test_deployment_work import says

WINDOWS = cscmake.variant(
    Host.WINDOWS, OsVersion.WINDOWS_10, Architecture.X64, Compiler.MSVC, Generator.VISUAL_STUDIO_2022
)
SMOKE = next(p for p in standard_profiles() if p.name == StandardProfile.SMOKE)
posix = pytest.mark.skipif(sys.platform == "win32", reason="the program is a shell script")
ASSESSORS = """
from csorchestrator.ci.smoke import SmokeRun, exit_code, opengl

def solved(run: SmokeRun) -> list[str]:
    written = run.out / "result.txt"
    if not written.is_file():
        return ["result.txt not written"]
    return [] if written.read_text() == "42" else [f"found {written.read_text()}", f"in {run.configuration.name}"]

def called_together(run: SmokeRun) -> list[str]:
    return [*exit_code(run, 3), *opengl(run, 3, 3)]

def raises(run):
    raise RuntimeError("a bug")

def nothing(run):
    return None
"""


def _project() -> tuple[Project, DeploymentOf]:
    p = Project("libs", variants=(LINUX, CLANG, WINDOWS), git="https://github.com/org", version="1.2.0")
    p.repo("csCMake", ref="v1.4.0")
    return p, p.repo("viewer", ref="main").build(CsCMake(RELEASE)).deployment("app")


# --- the recipe


def test_a_test_in_every_variant_that_runs_it() -> None:
    p, app = _project()
    app.smoke("bin/app", "--smoke").smoke(
        "bin/app", "solve", name="solve", on={Host.WINDOWS: None, Host.LINUX: ("bin/app", "-s")}
    )
    steps = [s for s in p.steps() if isinstance(s, SmokeStep)]
    assert [(s.id, s.variant, s.command) for s in steps] == [
        ("smoke/app", LINUX, ("bin/app", "--smoke")),
        ("smoke/app/solve", LINUX, ("bin/app", "-s")),
        ("smoke/app", CLANG, ("bin/app", "--smoke")),
        ("smoke/app/solve", CLANG, ("bin/app", "-s")),
        ("smoke/app", WINDOWS, ("bin/app", "--smoke")),
    ]
    assert steps[0].needs == ("deployment/app",)


def test_on_request_here_always_in_a_workflow() -> None:
    p, app = _project()
    app.smoke("bin/app")
    for profile, expected in ((ALL, 0), (ALL.for_workflow(), 3)):
        plan = make_plan(p.steps(), profile).value
        assert plan is None or sum(isinstance(e.step, SmokeStep) for e in plan.selected) == expected
    assert {t.id.split("/")[0] for t in p.steps() if any(s.target.matches(t) for s in SMOKE.selections)} == {
        "deployment",
        "smoke",
    }


def test_requirements_combine_in_any_nesting() -> None:
    def mine() -> tuple[Any, ...]:
        return env(CONFIG="{files}/c.json"), files("tests/c.json")

    _, app = _project()
    app.smoke("bin/app", requires=(mine(), env(THREADS="2", CONFIG="{files}/c.json"), apt("xvfb"), apt("xvfb")))
    (test,) = app.tests
    assert dict(test.needs.environment) == {"CONFIG": "{files}/c.json", "THREADS": "2"}
    assert (test.needs.files, test.needs.apt) == (("tests/c.json",), ("xvfb",))


def test_a_gui_of_qt_is_a_tuple_of_requirements() -> None:
    _, app = _project()
    app.smoke("bin/app", requires=(qt_gui(), env(MINE="1"), display()))
    needs = app.tests[0].needs
    assert needs.display and needs.software_opengl == "opengl32sw.dll"
    assert dict(needs.environment) == {"QT_FORCE_STDERR_LOGGING": "1", "MINE": "1"}
    assert dict(needs.runner_environment) == {"QT_OPENGL": "software", "GALLIUM_DRIVER": "llvmpipe"}
    app.smoke("bin/app", name="both", requires=(runner_env(A="1"), env(A="1")))
    assert (app.tests[1].needs.environment, app.tests[1].needs.runner_environment) == ((("A", "1"),), ())


def test_one_assessor_or_several() -> None:
    _, app = _project()
    app.smoke("bin/app", assessor=opengl(3, 3)).smoke("bin/app", name="b", assessor=[output_has("a"), opengl(3, 3)])
    assert [len(t.assessors) for t in app.tests] == [1, 2]


@pytest.mark.parametrize(
    ("program", "more", "said"),
    [
        ("bin/app", {"requires": (env(A="1"), env(A="2"))}, "two values of A"),
        ("bin/app", {"requires": files("a/x", "b/x")}, "two files named x"),
        ("bin/app", {"requires": files("../x")}, "'../x' is not a file of the project"),
        ("bin/app", {"assessor": Assessor("/etc/x.py", "f")}, "'/etc/x.py' is not a file of the project"),
        ("bin/app", {"requires": env(A="{files}/x")}, "{files} and no files required"),
        ("/bin/app", {}, "'/bin/app' is not a program of the deployment"),
        ("bin/app", {"on": {Host.WINDOWS: ()}}, "'' is not a program of the deployment"),
        ("bin/app", {"timeout": 0}, "timeout 0"),
        ("bin/app", {"name": "a b"}, "name 'a b'"),
        ("bin/app", {"requires": (env(A="1"), runner_env(A="2"))}, "two values of A"),
        ("bin/app", {"requires": (qt_gui(), software_opengl())}, "two libraries of the software OpenGL"),
        ("bin/app", {"requires": software_opengl("../a.dll")}, "'../a.dll' is not the name of a library"),
        ("bin/app", {"assessor": file_written("../x")}, "'../x' is not a file of {out}"),
    ],
)
def test_a_mistake_in_the_recipe(program: str, more: dict[str, Any], said: str) -> None:
    _, app = _project()
    with pytest.raises(ProjectError, match=re.escape(f"viewer: smoke test of app: {said}")):
        app.smoke(program, **more)


def test_several_tests_have_names() -> None:
    _, app = _project()
    with pytest.raises(ProjectError, match="a second one needs a name"):
        app.smoke("bin/app").smoke("bin/app", "--other")
    with pytest.raises(ProjectError, match="'x' said twice"):
        app.smoke("bin/app", name="x").smoke("bin/app", name="x")
    with pytest.raises(ValueError, match="not a name of an apt package"):
        apt("xvfb; rm")


# --- a run


class Tried:
    """A deployment archived, whose program is ``script``."""

    def __init__(self, tmp_path: Path, script: str, configs: tuple[str, ...] = ("Release",)) -> None:
        self.project, self.lines = tmp_path / "project", list[str]()
        (self.project / "tests").mkdir(parents=True)
        (self.project / "tests/assess.py").write_text(ASSESSORS)
        build, deploy = tmp_path / "build", tmp_path / "deploy"
        says(build, deploy, configs)
        for config in configs:
            program = deploy / f"app-{config}/bin/app"
            program.parent.mkdir(parents=True)
            program.write_text(f"#!/bin/sh\n{script}\n")
            program.chmod(0o755)
        self.deploy, self.build, self.out = deploy, build, tmp_path / "archives"
        self.configurations = tuple(Configuration(c.lower()) for c in configs)

    def run(self, *arguments: str, token: CancellationToken | None = None, **more: Any) -> Result[None]:
        archived = make_deployment(
            DeploymentWork(
                project="libs",
                version="1",
                deployment=Deployment("app", "viewer"),
                part="v",
                configurations=self.configurations,
                build=self.build,
                out=self.out,
            )
        )
        assert archived.ok, archived.diagnostics
        work = SmokeWork(
            deployment="app",
            command=("bin/app", *arguments),
            archives=self.out,
            project=self.project,
            where=more.pop("where", Where.LOCAL),
            timeout=more.pop("timeout", 30.0),
            **more,
        )
        return make_smoke(work, token or CancellationToken(), self.lines.append)


def _codes(found: Sequence[Diagnostic]) -> list[str]:
    return [d.code for d in found]


@posix
def test_the_program_runs_from_its_archive_in_an_empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LD_LIBRARY_PATH", "/somewhere")
    script = 'echo "in $(pwd)"; ls -A; echo "libraries: $LD_LIBRARY_PATH"; echo "$1 $2 $DATA"; cat "$2"; echo no >&2'
    tried = Tried(tmp_path, script, ("Debug", "Release"))
    (tried.project / "tests/data").mkdir()
    (tried.project / "tests/data/x.txt").write_text("the data")
    done = tried.run(
        "{folder}/a",
        "{files}/data/x.txt",
        environment=(("DATA", "{files}/data"),),
        files=("tests/data",),
    )
    assert done.ok and not done.diagnostics, done.diagnostics
    text = "\n".join(tried.lines)
    assert "the data" in text and "no" in tried.lines and "libraries: " in tried.lines  # none of the caller's
    assert str(tmp_path) not in text.replace(str(tried.project), "")  # neither the build nor the workspace
    assert "app (debug): passed, exit code 0" in text and "app (release): passed, exit code 0" in text
    (where,) = {line for line in tried.lines if line.startswith("in ") and "-debug" in line} or {""}
    assert not where or where.endswith("/out")

    whole = Tried(tmp_path / "whole", script)
    assert whole.run("a", "/dev/null", clean_environment=False).ok
    assert "libraries: /somewhere" in whole.lines


@posix
def test_another_exit_code_in_every_configuration(tmp_path: Path) -> None:
    tried = Tried(tmp_path, "echo broken; exit 3", ("Debug", "Release"))
    failed = tried.run()
    assert _codes(failed.errors) == [SmokeCode.EXIT_CODE] * 2  # the second one is tried too
    assert failed.errors[0].message == "app (debug): exit code 3, expected 0"
    assert "the files of the deployment (1): bin/app" in tried.lines
    assert tried.run(exit_code=3).ok and tried.run(exit_code=None).ok


@posix
def test_a_crash_is_named(tmp_path: Path) -> None:
    assert "ended by SIGSEGV" in Tried(tmp_path, "kill -SEGV $$").run().errors[0].message


@posix
def test_a_program_that_does_not_end(tmp_path: Path) -> None:
    tried = Tried(tmp_path, "echo started; sleep 60")
    late = tried.run(timeout=0.5)
    assert _codes(late.errors) == [SmokeCode.TIMEOUT] and "started" in tried.lines
    token = CancellationToken()
    token.cancel()
    assert _codes(tried.run(token=token).errors) == [SmokeCode.STOPPED]


@posix
@pytest.mark.parametrize(
    ("script", "function", "codes", "said"),
    [
        ("printf 42 > result.txt", "solved", [], ""),
        ("printf 41 > result.txt", "solved", [SmokeCode.ASSESSED] * 2, "app (release): found 41"),
        ("true", "solved", [SmokeCode.ASSESSED], "result.txt not written"),
        ("true", "raises", [SmokeCode.ASSESSOR], "raised RuntimeError: a bug"),
        ("true", "nothing", [SmokeCode.ASSESSOR], "returned None, not a list of texts"),
        ("true", "absent", [SmokeCode.ASSESSOR], "no such function"),
    ],
)
def test_an_assessor(tmp_path: Path, script: str, function: str, codes: list[str], said: str) -> None:
    done = Tried(tmp_path, script).run(assessors=(Assessor("tests/assess.py", function),))
    assert _codes(done.diagnostics) == codes and (not said or said in done.errors[0].message)


@posix
def test_an_assessor_after_the_exit_code_only(tmp_path: Path) -> None:
    tried = Tried(tmp_path, "exit 1")
    assessor = Assessor("tests/assess.py", "solved")
    assert _codes(tried.run(assessors=(assessor,)).errors) == [SmokeCode.EXIT_CODE]
    assert _codes(tried.run(assessors=(assessor,), exit_code=None).errors) == [SmokeCode.ASSESSED]
    (tried.project / "tests/assess.py").write_text("import no_such_module")
    assert "ModuleNotFoundError" in tried.run(assessors=(assessor,)).errors[0].message


@posix
@pytest.mark.parametrize(
    ("script", "said"),
    [
        ("echo ready, OpenGL 4.5; echo 1 > a.txt", []),
        (
            "echo OpenGL 4.5, then OpenGL 2.1; touch a.txt",
            ["'ready' is not in the output", "a.txt is empty", "OpenGL 2.1, expected 3.3 or later"],
        ),
        (
            "echo ready, 1 OpenGL view",
            ["a.txt not written", "no version of OpenGL in the output (as: OpenGL 4.5)"],
        ),
    ],
)
def test_the_common_assessors_are_all_asked(tmp_path: Path, script: str, said: list[str]) -> None:
    tried = Tried(tmp_path, script)
    done = tried.run(assessors=(output_has("ready"), file_written("a.txt"), opengl(3, 3)))
    assert [d.message for d in done.errors] == [f"app (release): {text}" for text in said]
    passed = "passed, exit code 0; assessed: output has 'ready', a.txt written, OpenGL 3.3 or later"
    assert any(line.endswith(passed) for line in tried.lines) is (not said)


@posix
def test_the_common_assessors_called_in_one_of_the_project(tmp_path: Path) -> None:
    mine = (Assessor("tests/assess.py", "called_together"),)
    assert Tried(tmp_path / "a", "echo OpenGL 3.3; exit 3").run(assessors=mine, exit_code=None).ok
    failed = Tried(tmp_path / "b", "echo OpenGL 3.2").run(assessors=mine, exit_code=None)
    assert [d.message.partition(": ")[2] for d in failed.errors] == [
        "exit code 0, expected 3",
        "OpenGL 3.2, expected 3.3 or later",
    ]


# --- a screen, the software OpenGL


@posix
def test_a_screen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The session's; without one a virtual X server, always on a runner, where it is installed."""
    tools = tmp_path / "tools"
    tools.mkdir()
    xvfb = tools / "xvfb-run"
    xvfb.write_text('#!/bin/sh\n[ "$1" = -a ] && shift\necho virtual\n"$@"\n')
    xvfb.chmod(0o755)
    tried = Tried(tmp_path, "echo started")
    monkeypatch.setattr(smoke, "this_host", lambda: Host.LINUX)
    monkeypatch.setattr(smoke, "installed", lambda: frozenset())
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)

    monkeypatch.setenv("DISPLAY", ":7")
    assert tried.run(display=True).ok and "virtual" not in tried.lines

    monkeypatch.delenv("DISPLAY")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    tried.lines.clear()
    none = tried.run(display=True)
    assert _codes(none.errors) == [SmokeCode.DISPLAY] and "started" not in tried.lines
    assert "sudo apt-get install -y xvfb xauth" in (none.errors[0].hint or "")
    assert tried.run().ok  # it asks for none

    monkeypatch.setattr(shutil, "which", lambda name: str(xvfb))
    tried.lines.clear()
    assert tried.run(display=True).ok and "virtual" in tried.lines

    asked: list[str] = []

    def install(wanted: Sequence[Any], token: object, say: object) -> Result[None]:
        asked.extend(p.name for p in wanted)
        return Result.success(None)

    monkeypatch.setattr(smoke, "install", install)
    monkeypatch.setattr(smoke, "clean_environment", lambda: {"PATH": f"{tools}:/usr/bin:/bin"})
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    monkeypatch.setenv("DISPLAY", ":7")
    tried.lines.clear()
    assert tried.run(display=True, where=Where.GITHUB).ok
    assert asked == ["xvfb", "xauth"] and "virtual" in tried.lines


@posix
def test_a_crash_on_a_virtual_screen_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke, "_screen", lambda work: Result.success(("/bin/sh", "-c", '"$@"; exit $?', "sh")))
    failed = Tried(tmp_path, "kill -SEGV $$").run(display=True)
    assert "exit code 139 (SIGSEGV), expected 0" in failed.errors[0].message


@posix
def test_the_software_opengl_is_next_to_the_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On a Windows runner only; the deployment's own library is left."""
    made = tmp_path / "mesa"
    made.mkdir()
    for name in (mesa.OPENGL, mesa.GALLIUM):
        (made / name).write_text(f"mesa {name}")
    monkeypatch.setattr(smoke, "fetch", lambda token, say: Result.success(made))
    tried = Tried(tmp_path, 'cd "$(dirname "$0")"; for f in *.dll; do echo "$f: $(cat "$f")"; done')
    wanted: dict[str, Any] = {"software_opengl": "opengl32sw.dll", "where": Where.GITHUB}
    added = "opengl32sw.dll: mesa opengl32.dll"
    for host, where, there in (
        (Host.WINDOWS, Where.GITHUB, True),
        (Host.WINDOWS, Where.LOCAL, False),
        (Host.LINUX, Where.GITHUB, False),
    ):
        monkeypatch.setattr(smoke, "this_host", lambda host=host: host)
        tried.lines.clear()
        assert tried.run(**{**wanted, "where": where}).ok
        assert (added in tried.lines) is there
        assert ("libgallium_wgl.dll: mesa libgallium_wgl.dll" in tried.lines) is there

    monkeypatch.setattr(smoke, "this_host", lambda: Host.WINDOWS)
    (tried.deploy / "app-Release/bin/opengl32sw.dll").write_text("its own")
    tried.lines.clear()
    assert tried.run(**wanted).ok and "opengl32sw.dll: its own" in tried.lines

    monkeypatch.setattr(
        smoke, "fetch", lambda token, say: Result.failure([Diagnostic.error(mesa.MesaCode.DOWNLOAD, "no network")])
    )
    assert _codes(tried.run(**wanted).errors) == [mesa.MesaCode.DOWNLOAD]


@posix
def test_the_system_packages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Here: what is missing said, with the command, before the program starts; on a runner: installed."""
    tried = Tried(tmp_path, "echo started", ("Debug", "Release"))
    for folder in tried.deploy.iterdir():
        (folder / "system-requirements.txt").write_text("libc6: libc.so.6\napt install libc6 libxcb-cursor0\n")
        assert system_requirements(folder) == ("libc6", "libxcb-cursor0")
    monkeypatch.setattr(smoke, "this_host", lambda: Host.LINUX)
    monkeypatch.setattr(smoke, "installed", lambda: frozenset({"libc6"}))
    lacking = tried.run(apt=("xvfb",))
    assert _codes(lacking.errors) == [SmokeCode.SYSTEM] and "started" not in tried.lines  # said once
    assert "sudo apt-get install -y libxcb-cursor0 xvfb" in (lacking.errors[0].hint or "")

    asked: list[str] = []

    def install(wanted: Sequence[Any], token: object, say: object) -> Result[None]:
        asked.extend(p.name for p in wanted)
        return Result.success(None)

    monkeypatch.setattr(smoke, "install", install)
    assert tried.run(apt=("xvfb",), where=Where.GITHUB).ok
    assert asked[:2] == ["libxcb-cursor0", "xvfb"]

    monkeypatch.setattr(smoke, "installed", lambda: None)  # not a machine with dpkg
    unknown = tried.run()
    assert unknown.ok and {d.code for d in unknown.warnings} == {SmokeCode.SYSTEM_NOT_CHECKED}


def test_what_is_not_there(tmp_path: Path) -> None:
    tried = Tried(tmp_path, "true")
    assert _codes(tried.run(files=("tests/none",)).errors) == [SmokeCode.PROJECT_FILE]
    (tried.deploy / "app-Release/bin/app").rename(tried.deploy / "app-Release/bin/other")
    assert _codes(tried.run().errors) == [SmokeCode.PROGRAM]
    work = SmokeWork(
        deployment="app",
        command=("bin/app",),
        archives=tmp_path / "none",
        project=tried.project,
        where=Where.LOCAL,
        timeout=1,
    )
    assert _codes(make_smoke(work, CancellationToken(), print).errors) == [SmokeCode.NO_ARCHIVE]


@pytest.mark.skipif(sys.platform != "win32", reason="a program of Windows")
def test_a_program_of_windows(tmp_path: Path) -> None:
    tried = Tried(tmp_path, "")
    (tried.deploy / "app-Release/bin/app").unlink()
    shutil.copy(Path(clean_environment()["PATH"]) / "hostname.exe", tried.deploy / "app-Release/bin/app.exe")
    done = tried.run()
    assert done.ok, done.diagnostics


# --- the backends


def _ready(tmp_path: Path, p: Project, script: str) -> tuple[Path, Path]:
    """A workspace where ``viewer`` is built, and the project with its assessors."""
    tried = Tried(tmp_path / "made", script)
    workspace = tmp_path / "ws"
    for variant in (LINUX, CLANG):
        deploy = workspace / "deploy" / variant.name / "viewer"
        shutil.copytree(tried.deploy, deploy)
        says(workspace / "build" / variant.name / "viewer" / "release", deploy, ("Release",))
    return workspace, tried.project


def _local(plan: Plan, workspace: Path, project: Path | None) -> list[str]:
    backend = make_backend(BackendKind.LOCAL, ()).value
    assert backend is not None
    events: list[object] = []
    bus = EventBus()
    bus.subscribe(events.append)
    Executor(plan=plan, backend=backend, bus=bus, workspace=workspace, project=project).run()
    return [str(e) for e in events]


@posix
def test_the_profile_smoke_here(tmp_path: Path) -> None:
    p, app = _project()
    app.smoke("bin/app", "hello", on={Host.WINDOWS: None}, assessor=Assessor("tests/assess.py", "solved"))
    session = Session.open(p.recipe(profiles=standard_profiles()), tmp_path / "made/project", tmp_path / "ws")
    workspace, project = _ready(tmp_path, p, "printf 42 > result.txt; echo $1")
    steps = list(session.value.steps(SMOKE).value or ()) if session.value is not None else []
    only_linux = [s for s in steps if getattr(s.scope, "variant", LINUX) != WINDOWS]
    plan = make_plan(only_linux, SMOKE).value
    assert plan is not None
    events = _local(plan, workspace, project)
    assert sum("app (release): passed, exit code 0; assessed: solved" in e for e in events) == 2

    (project / "tests/assess.py").unlink()
    events = _local(plan, workspace, project)
    assert any("tests/assess.py: not in the project" in e for e in events)
    assert not any(e == "hello" for e in events)  # nothing ran


@posix
def test_a_smoke_test_in_a_generated_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p, app = _project()
    app.smoke("bin/app", "{folder}/a b", assessor=Assessor("tests/assess.py", "solved"), requires=env(N="42"))
    app.smoke("bin/app", "--version", name="version", on={Host.WINDOWS: None})
    workspace, project = _ready(tmp_path, p, 'printf "$N" > result.txt; echo "$1"')
    session = Session.open(p.recipe(), project, tmp_path / "other").value
    assert session is not None
    generated = generate_github(session, "all", "1.0.0")
    assert generated.value is not None, generated.diagnostics
    build = generated.value.split("\n  release:\n")[0]
    assert "Checkout the project" in build  # for the assessor
    assert build.index("Upload artifact") < build.index("Smoke test of deployment app")
    assert build.count("- name: Smoke test of deployment app\n") == 1  # one step for every variant
    second = build.split('- name: "Smoke test of deployment app (version)"')
    second = second if len(second) == 2 else build.split("- name: Smoke test of deployment app (version)")
    assert "if: " in second[1].split("\n      - ")[0]  # not on Windows

    shutil.copytree(workspace, project / "_csw")
    monkeypatch.chdir(project)
    deploy = project / "_csw/deploy" / LINUX.name / "viewer"
    says(project / "_csw/build" / LINUX.name / "viewer/release", deploy, ("Release",))
    monkeypatch.setattr(smoke, "installed", lambda: frozenset())
    found = [json.loads(r) if r.startswith('"') else r for r in re.findall(r"run: (.*csorchestrator-ci .*)", build)]
    out = io.StringIO()
    for wanted in ("deployment", "smoke"):
        line = next(c for c in found if f"csorchestrator-ci {wanted}" in c)
        said = shlex.split(line.replace("${{ matrix.variant }}", LINUX.name))[1:]
        assert main(said, out=out, err=out) == 0, out.getvalue()
    assert "assessed: solved" in out.getvalue() and "/a b" in out.getvalue()

    summary = tmp_path / "summary.md"
    monkeypatch.setenv(SUMMARY, str(summary))
    assert main(said, out=out, err=out) == 0 and not summary.exists()  # one that passes says nothing
    assert main([w.replace("--env=N=42", "--env=N=41") for w in said], out=out, err=out) == 1
    assert summary.read_text().startswith("### ❌ Smoke test of app\n\n```text\napp (")

    os.remove(project / "tests/assess.py")
    refused = generate_github(session, "all", "1.0.0")
    assert SmokeCode.PROJECT_FILE in _codes(refused.errors)


def test_a_gui_test_on_a_runner_and_here() -> None:
    """The variables for a runner in its command only."""
    p, app = _project()
    app.smoke("bin/app", requires=qt_gui(), assessor=opengl(3, 3))
    step = next(s for s in p.steps() if isinstance(s, SmokeStep))
    github, local = (words(smoke_work(step, Path("ws"), Path("p"), where)) for where in (Where.GITHUB, Where.LOCAL))
    assert "--env=QT_OPENGL=software" in github and "--env=QT_OPENGL=software" not in local
    for command in (github, local):
        assert "--display" in command and "--env=QT_FORCE_STDERR_LOGGING=1" in command
        assert command[command.index("--expect-opengl") + 1 :][:2] == ["3", "3"]


def test_a_step_of_the_recipe_is_data() -> None:
    p, app = _project()
    app.smoke("bin/app", "a b")
    step = next(s for s in p.steps() if isinstance(s, SmokeStep))
    assert dict(step.settings()) == {"command": "bin/app 'a b'"} and replace(step) == step
