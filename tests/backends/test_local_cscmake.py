"""The local CMake handler, with a fake cmake / ctest that logs its arguments."""

import json
import sys
from pathlib import Path, PurePosixPath

import pytest

from csorchestrator.api.extension import BackendKind, make_backend
from csorchestrator.backends import local_cscmake
from csorchestrator.backends.backend import Places
from csorchestrator.backends.local import LocalCode
from csorchestrator.backends.local_cscmake import CsCMakeRunCode, Included, check_cscmake, read_layout
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.configuration import Configuration, OnlyConfigurations
from csorchestrator.domain.cscmake_build import (
    PROJECT_SETUP,
    THE_PROJECT,
    CsCMakeBuild,
    FromCheckout,
    Layout,
    Tool,
    name_sources,
)
from csorchestrator.domain.events import RunFinished, Status, StepFinished, StepOutput
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.profile import DEFAULT, NamedActions, Profile, Selection, StepTarget
from csorchestrator.domain.step import Step
from csorchestrator.domain.workspace import CSCMAKE, STANDALONE_WORKSPACE
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.executor import Executor
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE, BuildFolders, CsCMake

LINUX = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
FMT = Checkout(id="fmt", url="file:///fmt", ref="main", folder=PurePosixPath("src/fmt"))
BUILD_FMT = cscmake.build(id="build/fmt", source=FromCheckout("fmt"), variant=LINUX, configurations=(DEBUG, RELEASE))
SRC_INCLUDE = "${sourceParentDir}/csCMake/presets/layout/src.json"
STANDALONE_INCLUDE = "${sourceDir}/_csw/src/csCMake/presets/layout/standalone.json"


def _setup(folder: Path, *includes: object) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / PROJECT_SETUP).write_text(json.dumps({"version": 10, "include": list(includes)}), encoding="utf-8")
    return folder


@pytest.fixture
def fake_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """cmake and ctest replaced by a script that appends its words to the returned log."""
    log = tmp_path / "tools.log"
    script = tmp_path / "fake_tool.py"
    script.write_text(
        "import sys\n"
        f"with open({str(log)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "sys.exit(3 if any(a.endswith('-fail') for a in sys.argv[1:]) else 0)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(local_cscmake, "launcher", lambda tool: (sys.executable, str(script), tool.value))
    return log


def test_the_layout_a_project_includes(tmp_path: Path) -> None:
    src = read_layout(_setup(tmp_path / "a", SRC_INCLUDE))
    assert src == Included(Layout.SRC.value) and src.is_(Layout.SRC) and not src.is_(Layout.STANDALONE)
    windows = read_layout(_setup(tmp_path / "b", 3, "${sourceDir}\\_csw\\csCMake\\presets\\layout\\standalone.json"))
    assert windows == Included(Layout.STANDALONE.value)
    assert "not a csCMake project" in str(read_layout(tmp_path / "none"))
    assert "includes no csCMake layout" in str(read_layout(_setup(tmp_path / "c", "other.json")))
    assert read_layout(_setup(tmp_path / "d", "x/presets/layout/env-short.json")) == Included("env-short")
    (tmp_path / "e").mkdir()
    (tmp_path / "e" / PROJECT_SETUP).write_text("{", encoding="utf-8")
    assert "cannot read" in str(read_layout(tmp_path / "e"))


def _own_setup(folder: Path, environment: dict[str, str]) -> Path:
    """A fork's setup: csCMake's common presets, its own ``cscmake-project-setup`` (values of its own)."""
    folder.mkdir()
    setup = {
        "version": 10,
        "include": ["${sourceParentDir}/csCMake/presets/csCMakeProjectSetup-common.json"],
        "configurePresets": [
            {"name": "cscmake-project-setup-linux", "hidden": True},
            {"name": "cscmake-project-setup", "hidden": True, "environment": environment, "cacheVariables": {}},
        ],
    }
    (folder / PROJECT_SETUP).write_text(json.dumps(setup), encoding="utf-8")
    return folder


def test_the_layout_a_project_defines_itself(tmp_path: Path) -> None:
    """A fork sets values of its own in ``cscmake-project-setup``: its layout is csCMake's with the same workspace
    root and build folder names."""
    long_names = {"CSCMAKE_BUILD_SUB_DIR": "$env{CSCMAKE_CSV1_SUB_DIR}"}
    src = read_layout(_own_setup(tmp_path / "a", {"CSCMAKE_WORKSPACE_ROOT": "${sourceParentDir}/..", **long_names}))
    assert src == Included(Layout.SRC.value)
    env = read_layout(
        _own_setup(tmp_path / "b", {"CSCMAKE_WORKSPACE_ROOT": "$penv{CSCMAKE_WORKSPACE_ROOT}", **long_names})
    )
    assert env == Included("env")
    short = {
        "CSCMAKE_WORKSPACE_ROOT": "${sourceParentDir}/../",
        "CSCMAKE_BUILD_SUB_DIR": "$env{CSCMAKE_CSV1_SUB_DIR_SHORT}",
    }
    assert read_layout(_own_setup(tmp_path / "c", short)) == Included("src-short")
    assert "includes no csCMake layout" in str(
        read_layout(_own_setup(tmp_path / "d", {"CSCMAKE_WORKSPACE_ROOT": "/x"}))
    )


def _project_build() -> CsCMakeBuild:
    build = cscmake.build(id="build/app", source=THE_PROJECT, variant=LINUX, configurations=(DEBUG,))
    (named,) = name_sources((build,), "app")
    assert isinstance(named, CsCMakeBuild)
    return named


def test_before_the_run_the_tools(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(local_cscmake, "launcher", lambda tool: None)
    problems = check_cscmake(BUILD_FMT, Places(workspace=tmp_path))
    assert [(d.code, d.message.split(" ")[0]) for d in problems] == [
        (CsCMakeRunCode.TOOL, Tool.CMAKE.value),
        (CsCMakeRunCode.TOOL, Tool.CTEST.value),
    ]


def test_before_the_run_the_project_its_workspace_and_its_layout(fake_tools: Path, tmp_path: Path) -> None:
    project = _setup(tmp_path / "app", STANDALONE_INCLUDE)
    workspace = project / STANDALONE_WORKSPACE
    assert check_cscmake(_project_build(), Places(workspace=workspace, project=project)) == ()
    assert [d.code for d in check_cscmake(_project_build(), Places(workspace=workspace))] == [CsCMakeRunCode.NO_PROJECT]
    (elsewhere,) = check_cscmake(_project_build(), Places(workspace=tmp_path / "ws", project=project))
    assert elsewhere.code == CsCMakeRunCode.WORKSPACE and elsewhere.hint is not None
    _setup(project, SRC_INCLUDE)
    (layout,) = check_cscmake(_project_build(), Places(workspace=workspace, project=project))
    assert layout.code == CsCMakeRunCode.LAYOUT
    assert (
        layout.message.startswith("the project uses csCMake's 'src' layout") and "needs 'standalone'" in layout.message
    )


def _run(workspace: Path, steps: tuple[Step, ...], profile: Profile, project: Path | None = None) -> list[object]:
    backend = make_backend(BackendKind.LOCAL, ()).value
    assert backend is not None
    plan = make_plan(name_sources(steps, project.name if project else "p"), profile)
    assert plan.value is not None, plan.errors
    bus = EventBus()
    events: list[object] = []
    bus.subscribe(events.append)
    Executor(plan=plan.value, backend=backend, bus=bus, workspace=workspace, project=project).run()
    return events


def _build_fmt(*actions: str, configurations: tuple[object, ...] = (DEBUG,)) -> Profile:
    chosen = OnlyConfigurations(frozenset(configurations))  # type: ignore[arg-type]
    selection = Selection(
        target=StepTarget("build/fmt"),
        actions=NamedActions(actions) if actions else DEFAULT,
        configurations=chosen,
    )
    return Profile(name="p", selections=(selection,))


def _status(events: list[object]) -> tuple[Status, list[str]]:
    """The run's status, the codes of every step's diagnostics and the run's."""
    finished = events[-1]
    assert isinstance(finished, RunFinished)
    steps = [d.code for e in events if isinstance(e, StepFinished) for d in e.diagnostics]
    return finished.status, [*steps, *(d.code for d in finished.diagnostics)]


def test_a_build_runs_its_commands_in_the_checkout(fake_tools: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    _setup(workspace / "src" / "fmt", SRC_INCLUDE)
    (workspace / CSCMAKE).mkdir()
    events = _run(workspace, (FMT, BUILD_FMT), _build_fmt())
    assert _status(events) == (Status.SUCCESS, [])
    v = LINUX.name
    assert fake_tools.read_text(encoding="utf-8").splitlines() == [
        f"cmake --preset {v}-debug",
        f"cmake --build --preset build-{v}-debug",
        f"cmake --build --preset install-{v}-debug",
        f"ctest --preset test-{v}-debug",
    ]
    assert f"cmake --preset {v}-debug" in [e.line for e in events if isinstance(e, StepOutput)]


def test_build_configures_only_a_folder_without_a_cache(fake_tools: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    _setup(workspace / "src" / "fmt", SRC_INCLUDE)
    (workspace / CSCMAKE).mkdir()
    cache = workspace / "build" / LINUX.name / "fmt" / "release"
    cache.mkdir(parents=True)
    (cache / "CMakeCache.txt").write_text("", encoding="utf-8")
    events = _run(workspace, (FMT, BUILD_FMT), _build_fmt("build", configurations=(DEBUG, RELEASE)))
    assert _status(events) == (Status.SUCCESS, [])
    v = LINUX.name
    assert fake_tools.read_text(encoding="utf-8").splitlines() == [
        f"cmake --preset {v}-debug",
        f"cmake --build --preset build-{v}-debug",
        f"cmake --build --preset build-{v}-release",
    ]


def test_a_source_on_a_short_layout(fake_tools: Path, tmp_path: Path) -> None:
    """Its build folder has the variant's short name (found there: no configure), its install folder the id; the
    recipe and the source say the same names, or nothing runs."""
    workspace = tmp_path / "ws"
    source = _setup(workspace / "src" / "fmt", "${sourceParentDir}/csCMake/presets/layout/src-short.json")
    (workspace / CSCMAKE).mkdir()
    short = CsCMake(DEBUG, folders=BuildFolders.SHORT).step(
        id="build/fmt", source=FromCheckout("fmt"), variant=LINUX, needs=(), tags=frozenset()
    )
    cache = workspace / "build/v1lu24.04x64ggdn/fmt/debug"
    cache.mkdir(parents=True)
    (cache / "CMakeCache.txt").write_text("", encoding="utf-8")
    assert _status(_run(workspace, (FMT, short), _build_fmt("build"))) == (Status.SUCCESS, [])
    assert fake_tools.read_text(encoding="utf-8").splitlines() == [f"cmake --build --preset build-{LINUX.name}-debug"]
    (named,) = [s for s in name_sources((FMT, short), "p") if isinstance(s, CsCMakeBuild)]
    assert str(named.install_folder) == f"install/{LINUX.name}/fmt"

    events = _run(workspace, (FMT, BUILD_FMT), _build_fmt())
    assert _status(events) == (Status.FAILED, [CsCMakeRunCode.LAYOUT])
    (problem,) = [d for e in events if isinstance(e, StepFinished) for d in e.diagnostics]
    assert problem.hint is not None and "BuildFolders" in problem.hint
    _setup(source, SRC_INCLUDE)
    assert _status(_run(workspace, (FMT, short), _build_fmt("build"))) == (Status.FAILED, [CsCMakeRunCode.LAYOUT])


def test_what_is_checked_when_the_build_runs(fake_tools: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    assert _status(_run(workspace, (FMT, BUILD_FMT), _build_fmt())) == (
        Status.FAILED,
        [CsCMakeRunCode.SOURCE_MISSING],
    )
    _setup(workspace / "src" / "fmt", SRC_INCLUDE)
    assert _status(_run(workspace, (FMT, BUILD_FMT), _build_fmt())) == (
        Status.FAILED,
        [CsCMakeRunCode.CSCMAKE_MISSING],
    )
    (workspace / CSCMAKE).mkdir()
    _setup(workspace / "src" / "fmt", "$penv{CSCMAKE_ROOT}/presets/layout/env.json")
    assert _status(_run(workspace, (FMT, BUILD_FMT), _build_fmt())) == (Status.FAILED, [CsCMakeRunCode.LAYOUT])
    _setup(workspace / "src" / "fmt")
    assert _status(_run(workspace, (FMT, BUILD_FMT), _build_fmt())) == (Status.FAILED, [CsCMakeRunCode.NOT_CSCMAKE])
    assert not fake_tools.exists()  # nothing ran


def test_the_project_itself_is_built_in_its_folder(fake_tools: Path, tmp_path: Path) -> None:
    project = _setup(tmp_path / "app", STANDALONE_INCLUDE)
    workspace = project / STANDALONE_WORKSPACE
    (workspace / CSCMAKE).mkdir(parents=True)
    build = cscmake.build(id="build/fmt", source=THE_PROJECT, variant=LINUX, configurations=(DEBUG,))
    events = _run(workspace, (build,), _build_fmt("test"), project)
    assert _status(events) == (Status.SUCCESS, [])
    assert fake_tools.read_text(encoding="utf-8").splitlines() == [f"ctest --preset test-{LINUX.name}-debug"]


def test_delete_build_removes_the_build_folder_of_its_configurations(fake_tools: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    debug, release = (workspace / "build" / LINUX.name / "fmt" / c for c in ("debug", "release"))
    debug.mkdir(parents=True)
    release.mkdir(parents=True)
    events = _run(workspace, (FMT, BUILD_FMT), _build_fmt("delete-build"))
    assert _status(events) == (Status.SUCCESS, [])
    assert not debug.exists() and release.exists()


def test_a_failing_command_stops_the_build(fake_tools: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    _setup(workspace / "src" / "fmt", SRC_INCLUDE)
    (workspace / CSCMAKE).mkdir()
    fail = Configuration("fail")  # the fake tool exits 3 on a word ending in -fail
    build = cscmake.build(id="build/fmt", source=FromCheckout("fmt"), variant=LINUX, configurations=(fail,))
    events = _run(workspace, (FMT, build), _build_fmt(configurations=(fail,)))
    assert _status(events) == (Status.FAILED, [LocalCode.PROCESS_EXIT])
    assert fake_tools.read_text(encoding="utf-8").splitlines() == [f"cmake --preset {LINUX.name}-fail"]
