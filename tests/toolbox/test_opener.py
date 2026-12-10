"""Opening a folder in the developer's tools: the command per system, the project's venv in the terminal, the
repository's own ``open-code`` script with the build's variant, the generator's IDE file."""

import sys
from pathlib import Path

import pytest

from csorchestrator.toolbox.opener import Tool, ide_file, launch_for


def _linux(monkeypatch: pytest.MonkeyPatch, found: set[str]) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name in found else None)
    monkeypatch.delenv("TERMINAL", raising=False)


def test_the_file_manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _linux(monkeypatch, {"xdg-open"})
    launch = launch_for(Tool.FOLDER, tmp_path, project=tmp_path)
    assert launch is not None and launch.command == ("/usr/bin/xdg-open", str(tmp_path))
    _linux(monkeypatch, set())
    assert launch_for(Tool.FOLDER, tmp_path, project=tmp_path) is None
    monkeypatch.setattr(sys, "platform", "win32")
    launch = launch_for(Tool.FOLDER, tmp_path, project=tmp_path)
    assert launch is not None and launch.command == ("explorer", str(tmp_path))


def test_a_terminal_with_the_project_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project, folder = tmp_path / "project", tmp_path / "build"
    (project / ".venv" / "bin").mkdir(parents=True)
    folder.mkdir()
    _linux(monkeypatch, {"gnome-terminal", "xterm"})
    launch = launch_for(Tool.TERMINAL, folder, project=project)
    assert launch is not None and launch.command == ("/usr/bin/gnome-terminal", f"--working-directory={folder}")
    assert launch.cwd == folder and launch.env is not None
    assert launch.env["VIRTUAL_ENV"] == str(project / ".venv")
    assert launch.env["PATH"].startswith(str(project / ".venv" / "bin"))
    without = launch_for(Tool.TERMINAL, folder, project=folder)
    assert without is not None and without.env is None
    _linux(monkeypatch, set())
    assert launch_for(Tool.TERMINAL, folder, project=project) is None


def test_vs_code_through_the_repository_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, build = tmp_path / "src", tmp_path / "build"
    source.mkdir()
    build.mkdir()
    _linux(monkeypatch, {"code"})
    plain = launch_for(Tool.VSCODE, build, project=tmp_path, source=source, variant="gcc")
    assert plain is not None and plain.command == ("/usr/bin/code", str(source))
    (source / "open-code.sh").write_text("", encoding="utf-8")
    script = launch_for(Tool.VSCODE, build, project=tmp_path, source=source, variant="gcc")
    assert script is not None and script.command == ("bash", str(source / "open-code.sh"), "gcc")
    assert script.cwd == source
    _linux(monkeypatch, set())
    assert launch_for(Tool.VSCODE, build, project=tmp_path) is None


def test_the_ide_file_of_a_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _linux(monkeypatch, {"xdg-open"})
    assert ide_file(tmp_path / "none") is None and launch_for(Tool.IDE, tmp_path, project=tmp_path) is None
    (tmp_path / "smoke.slnx").write_text("", encoding="utf-8")
    launch = launch_for(Tool.IDE, tmp_path, project=tmp_path)
    assert launch is not None and launch.command == ("/usr/bin/xdg-open", str(tmp_path / "smoke.slnx"))
