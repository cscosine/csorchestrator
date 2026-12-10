"""Opening a project: the workspace records its project script, a workspace opened alone finds it again, a
workspace of another project is refused; the recent projects of the UIs."""

import io
import shutil
from pathlib import Path

import pytest

from csorchestrator.application import presentation
from csorchestrator.application.cli import ExitCode, main
from csorchestrator.application.opening import open_project, remember_opened
from csorchestrator.application.start import StartModel
from csorchestrator.engine.recent import KEPT, Recent, forget, load_recent, remember
from csorchestrator.engine.workspace_record import RECORD, RecordCode, read_record
from tests.smoke import smoke_recipe

SMOKE = Path(smoke_recipe.__file__)


def _project(root: Path) -> Path:
    root.mkdir(parents=True)
    script = root / "smoke_project.py"
    shutil.copy(SMOKE, script)
    return script


def test_the_workspace_records_its_project(tmp_path: Path) -> None:
    script = _project(tmp_path / "project")
    opened = open_project(script=script, workspace=None)
    assert opened.value is not None
    workspace = opened.value.session.workspace
    assert (workspace / RECORD).is_file() and "workspace" in opened.diagnostics[0].message  # created, said
    recorded = read_record(workspace)
    assert recorded.value is not None and recorded.value.script == script.resolve()
    assert recorded.value.recipe == "smoke"
    again = open_project(script=None, workspace=workspace)  # the workspace alone
    assert again.value is not None and again.value.script == script.resolve() and not again.diagnostics


def test_a_workspace_of_another_project_is_refused(tmp_path: Path) -> None:
    first, second = _project(tmp_path / "one"), _project(tmp_path / "two")
    workspace = tmp_path / "shared"
    assert open_project(script=first, workspace=workspace).value is not None
    refused = open_project(script=second, workspace=workspace)
    assert refused.value is None and [d.code for d in refused.errors] == [RecordCode.ANOTHER_PROJECT]
    first.unlink()  # the first project gone (moved): the workspace taken over, said
    taken = open_project(script=second, workspace=workspace)
    assert taken.value is not None and [d.code for d in taken.diagnostics] == [RecordCode.MOVED]


def test_a_folder_that_is_no_workspace(tmp_path: Path) -> None:
    refused = open_project(script=None, workspace=tmp_path)
    assert refused.value is None and [d.code for d in refused.errors] == [RecordCode.NOT_A_WORKSPACE]


def test_the_command_line_with_a_workspace_alone(tmp_path: Path) -> None:
    script = _project(tmp_path / "project")
    workspace = tmp_path / "ws"
    err = io.StringIO()
    assert main(["--recipe", str(script), "--workspace", str(workspace), "describe"], out=io.StringIO(), err=err) == 0
    out = io.StringIO()
    assert main(["--workspace", str(workspace), "describe"], out=out, err=err) == ExitCode.OK
    assert "recipe smoke" in out.getvalue()
    err = io.StringIO()
    assert main(["--workspace", str(tmp_path / "none"), "describe"], out=out, err=err) == ExitCode.INVALID
    assert "is no workspace of csorchestrator" in err.getvalue()


def test_the_recent_projects(tmp_path: Path) -> None:
    assert load_recent() == ()  # none yet (the tests' own folder: conftest)
    script = _project(tmp_path / "project")
    opened = open_project(script=script, workspace=None)
    assert opened.value is not None
    remember_opened(opened.value)
    [entry] = load_recent()
    assert entry.script == script.resolve() and entry.workspace == opened.value.session.workspace
    for i in range(KEPT + 2):
        remember(Recent(Path(f"/p{i}.py"), Path(f"/w{i}"), "2026-12-09T10:00:00+01:00"))
    recent = load_recent()
    assert len(recent) == KEPT and recent[0].script == Path(f"/p{KEPT + 1}.py")  # the last first
    remember(Recent(Path("/p5.py"), Path("/w5"), "later"))
    assert load_recent()[0].opened == "later" and len(load_recent()) == KEPT  # once
    forget(Path("/p5.py"), Path("/w5"))
    assert all(e.script != Path("/p5.py") for e in load_recent())


def test_the_start_screen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Open a script (then first in the recent ones), a recent one, a workspace alone; a failure is the screen's."""
    script = _project(tmp_path / "project")
    model = StartModel()
    assert model.state().recent == () and model.state().picked is None and not model.state().can_open_recent
    assert model.open_script(tmp_path / "none.py") is None
    assert [d.code for d in model.state().problems] == ["recipe.not-found"]
    opened = model.open_script(script, tmp_path / "ws")
    assert opened is not None and opened.session.workspace == (tmp_path / "ws").resolve()
    assert not model.state().problems
    model = StartModel()  # the next start
    [row] = model.state().recent
    assert row.openable and model.state().picked == 0 and model.state().can_open_recent
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")  # the temporary folder is in the home on Windows
    assert presentation.recent_line(row) == f"project  {script.parent.resolve()}  → {(tmp_path / 'ws').resolve()}"
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert presentation.recent_line(row) == "project  ~/project  → ~/ws"
    again = model.open_recent()
    assert again is not None and again.session.workspace == (tmp_path / "ws").resolve()
    alone = model.open_workspace(tmp_path / "ws")
    assert alone is not None and alone.script == script.resolve()
    script.unlink()
    model = StartModel()
    [row] = model.state().recent
    assert not row.openable and not model.state().can_open_recent
    assert presentation.recent_line(row).endswith("(the project script is not there)")
    model.forget_picked()
    assert model.state().recent == () and load_recent() == ()
    other = _project(tmp_path / "other")
    StartModel().open_script(other)
    remember(Recent(tmp_path / "gone.py", tmp_path / "ws", "later"))  # first, and not there
    assert StartModel().state().picked == 1  # the first one that can be opened
