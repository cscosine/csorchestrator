"""The folders of the project and of a step, opened in a tool (started, never waited for) or refused when the folder
or the tool is not there."""

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from csorchestrator.application import view_model
from csorchestrator.application.opening import open_project
from csorchestrator.application.view_model import Done, PlaceKind, Refused, RunViewModel, ViewCode
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.scope import PerVariant
from csorchestrator.toolbox.opener import Launch, Tool
from tests.smoke import smoke_recipe

Started = tuple[tuple[str, ...], Path]


def _vm(tmp_path: Path, started: list[Started]) -> RunViewModel:
    script = tmp_path / "project" / "smoke_project.py"
    script.parent.mkdir()
    script.write_text(Path(smoke_recipe.__file__).read_text(encoding="utf-8"), encoding="utf-8")
    opened = open_project(script=script, workspace=None)
    assert opened.value is not None
    return RunViewModel(opened.value.session, launch=lambda command, cwd, env: started.append((tuple(command), cwd)))


def test_the_places_of_the_project_and_of_a_build(tmp_path: Path) -> None:
    started: list[Started] = []
    vm = _vm(tmp_path, started)
    project, workspace = vm.project_places()
    assert (project.kind, project.path, project.there) == (PlaceKind.PROJECT, tmp_path / "project", True)
    assert workspace.kind is PlaceKind.WORKSPACE and workspace.path == tmp_path / "project" / "_csw"
    rows = vm.state().rows
    build = next(k for k, r in rows.items() if r.label.startswith("build/smokeA"))
    places = vm.places(build)
    assert isinstance(build.scope, PerVariant)
    platform = build.scope.variant.platform  # the variant of the build drawn first
    assert platform is not None
    # a folder per configuration; a multi-config generator (Visual Studio on Windows): one for all of them
    configurations = [None] if platform.generator.multi_config else [Configuration("debug"), Configuration("release")]
    builds = [p for p in places if p.kind is PlaceKind.BUILD]
    assert [p.kind for p in places] == [
        PlaceKind.SOURCES,
        *(PlaceKind.BUILD for _ in configurations),
        PlaceKind.INSTALL,
        PlaceKind.DEPLOY,
    ]
    sources = workspace.path / "src" / "smokeA"
    assert places[0].path == sources and not places[0].there and places[0].tools == ()
    assert [p.configuration for p in builds] == configurations
    assert all(p.source == sources and p.variant is not None and p.variant in str(p.path) for p in builds)
    checkout = next(k for k, r in rows.items() if r.label == "smokeA")
    assert [p.path for p in vm.places(checkout)] == [sources]
    missing = vm.open_place(Tool.FOLDER, places[1])
    assert isinstance(missing, Refused) and missing.diagnostics[0].code == ViewCode.PLACE_MISSING and not started


def _files_only(tool: Tool, folder: Path, **_: object) -> Launch | None:
    """Only a file manager on this "host" (the system's own is not looked for: the same test on every OS)."""
    return Launch(("files", str(folder)), folder) if tool is Tool.FOLDER else None


def test_a_place_opened_or_its_tool_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(view_model, "launch_for", _files_only)
    started: list[Started] = []
    vm = _vm(tmp_path, started)
    project = vm.project_places()[0]
    assert project.tools == (Tool.FOLDER,)  # no terminal, no VS Code on this "host"
    done = vm.open_place(Tool.FOLDER, project)
    assert isinstance(done, Done) and started == [(("files", str(project.path)), project.path)]
    none = vm.open_place(Tool.TERMINAL, project)
    assert isinstance(none, Refused) and none.diagnostics[0].code == ViewCode.TOOL_MISSING

    def broken(command: Sequence[str], cwd: Path, env: Mapping[str, str] | None) -> None:
        raise FileNotFoundError(command[0])

    failing = RunViewModel(vm._session, launch=broken)
    refused = failing.open_place(Tool.FOLDER, project)
    assert isinstance(refused, Refused) and refused.diagnostics[0].code == ViewCode.TOOL_MISSING
