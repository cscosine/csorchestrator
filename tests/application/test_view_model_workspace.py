"""The workspace moved from the UIs: asked first, the checkouts with local work all deleted or nothing moved, done
on a thread with every command refused meanwhile; a workspace given apart is not moved."""

import subprocess
import time
from pathlib import Path

from csorchestrator.application.opening import open_project
from csorchestrator.application.view_model import Confirm, Discard, Done, Refused, RunViewModel, ViewCode
from csorchestrator.engine.workspace_link import is_link
from tests.smoke import smoke_recipe


def _vm(tmp_path: Path, workspace: Path | None = None) -> RunViewModel:
    script = tmp_path / "project" / "smoke_project.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text(Path(smoke_recipe.__file__).read_text(encoding="utf-8"), encoding="utf-8")
    opened = open_project(script=script, workspace=workspace)
    assert opened.value is not None
    return RunViewModel(opened.value.session)


def _wait(vm: RunViewModel) -> None:
    deadline = time.monotonic() + 20
    while vm.moving:
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_kept_checkouts_all_deleted_or_nothing_moved(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    link = tmp_path / "project" / "_csw"
    repo = link / "src" / "mine"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "work.txt").write_text("mine", encoding="utf-8")
    asked = vm.move_workspace(tmp_path / "big")
    assert isinstance(asked, Confirm) and "kept, with work found nowhere else" in asked.question
    kept = asked.go()
    assert isinstance(kept, Discard) and [k.path for k in kept.kept] == [Path("src/mine")]
    none = kept.go(())
    assert isinstance(none, Refused) and none.diagnostics[0].code == ViewCode.KEPT and not is_link(link)
    done = kept.go([Path("src/mine")])
    assert isinstance(done, Done)
    _wait(vm)
    assert is_link(link) and not any((tmp_path / "big").iterdir())
    assert any("workspace" in d.message for d in vm.state().run.notices)


def test_refused_while_moving_and_for_a_workspace_given_apart(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    asked = vm.move_workspace(tmp_path / "big")
    assert isinstance(asked, Confirm)
    with vm._lock:  # the move's thread held back: the state as it is while moving
        assert isinstance(asked.go(), Done) and vm.moving
        refused = vm.run("all")
        assert isinstance(refused, Refused) and refused.diagnostics[0].code == ViewCode.MOVING
        assert vm.may_leave() is not None
    _wait(vm)
    given = _vm(tmp_path, workspace=tmp_path / "elsewhere")
    assert given.workspace_place() is None
    refused = given.move_workspace(tmp_path / "other")
    assert isinstance(refused, Refused) and refused.diagnostics[0].code == ViewCode.NOT_MOVABLE
