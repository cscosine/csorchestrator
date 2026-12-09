"""Moving the workspace: elsewhere, between two places, back in the project folder; it starts empty, the old content
deleted (a checkout with local work stops it), the developer's file saying the new place (B14)."""

import subprocess
from collections.abc import Iterable
from pathlib import Path

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.engine.move_workspace import MoveCode, apply_move, place_of, plan_move
from csorchestrator.engine.profiles import LOCAL_FILE, load_local
from csorchestrator.engine.workspace_link import is_link


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    (project / "_csw" / "build").mkdir(parents=True)
    (project / "_csw" / "build" / "a.txt").write_text("a", encoding="utf-8")
    (project / "_csw" / ".csorchestrator").mkdir()
    return project


def _codes(diagnostics: Iterable[Diagnostic]) -> list[str]:
    return [d.code for d in diagnostics]


def _move(project: Path, target: Path | None, discard: Iterable[Path] = ()) -> Result[Path]:
    planned = plan_move(project, target, discard=tuple(discard))
    assert planned.value is not None, planned.diagnostics
    return apply_move(planned.value)


def _workspace(project: Path) -> Path | None:
    local = load_local(project).value
    assert local is not None
    return local.workspace


def test_moved_away_then_on_then_back_home_each_time_empty(tmp_path: Path) -> None:
    project = _project(tmp_path)
    link = project / "_csw"
    big = tmp_path / "big" / "project"
    planned = plan_move(project, big)
    assert planned.value is not None
    assert planned.value.lines()[0] == f"move the workspace {link} to {big.resolve()}: it starts empty there"
    assert any("build" in line for line in planned.value.lines())  # what is deleted
    moved = apply_move(planned.value)
    assert moved.value == link and _codes(moved.diagnostics) == [MoveCode.MOVED]
    assert is_link(link) and place_of(project).real == big.resolve() and not any(big.iterdir())
    assert _workspace(project) == big.resolve()

    (link / "build").mkdir()
    other = tmp_path / "other"
    other.mkdir()  # an empty folder: fine
    _move(project, other)
    assert place_of(project).real == other.resolve() and not any(other.iterdir())
    assert big.is_dir() and not any(big.iterdir())  # emptied, kept

    (link / "build").mkdir()
    _move(project, None)
    assert not is_link(link) and link.is_dir() and not any(link.iterdir())
    assert _workspace(project) is None


def test_the_refusals(tmp_path: Path) -> None:
    project = _project(tmp_path)

    def refused(target: Path | None) -> list[str]:
        planned = plan_move(project, target)
        assert planned.value is None
        return _codes(planned.diagnostics)

    assert refused(None) == [MoveCode.ALREADY_THERE]
    for around in (project / "x", project, tmp_path):
        assert refused(around) == [MoveCode.TARGET_INVALID]
    full = tmp_path / "full"
    (full / "x").mkdir(parents=True)
    assert refused(full) == [MoveCode.NOT_EMPTY]
    (tmp_path / "file").write_text("", encoding="utf-8")
    assert refused(tmp_path / "file") == [MoveCode.TARGET_INVALID]
    big = tmp_path / "big"
    _move(project, big)
    assert refused(big) == [MoveCode.ALREADY_THERE]
    assert refused(big / "inner") == [MoveCode.TARGET_INVALID]  # into itself


def test_a_checkout_with_local_work_stops_it_unless_named(tmp_path: Path) -> None:
    project = _project(tmp_path)
    repo = project / "_csw" / "src" / "mine"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "work.txt").write_text("mine", encoding="utf-8")  # untracked: found nowhere else
    big = tmp_path / "big"
    planned = plan_move(project, big)
    assert planned.value is not None and planned.value.kept
    assert any("kept" in line for line in planned.value.lines())
    stopped = apply_move(planned.value)
    assert stopped.value is None and _codes(stopped.diagnostics) == [MoveCode.KEPT]
    assert (repo / "work.txt").is_file() and not is_link(project / "_csw")  # nothing touched
    _move(project, big, discard=[Path("src/mine")])
    assert is_link(project / "_csw") and not any(big.iterdir())


def test_the_developers_file_kept_as_it_is(tmp_path: Path) -> None:
    project = _project(tmp_path)
    path = project / LOCAL_FILE
    text = "# mine\n\n[profiles.p]\nselect = [{ all = true }]  # every step\n"
    path.write_text(text, encoding="utf-8")
    big, other = tmp_path / "big", tmp_path / "other"
    _move(project, big)
    assert path.read_text(encoding="utf-8").endswith(f"\n\n{text}") and _workspace(project) == big.resolve()
    _move(project, other)
    assert path.read_text(encoding="utf-8").endswith(f"\n\n{text}") and _workspace(project) == other.resolve()
    _move(project, None)
    assert path.read_text(encoding="utf-8") == f"\n{text}"


def test_a_wrong_file_is_never_written(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / LOCAL_FILE).write_text("[profiles.p\n", encoding="utf-8")
    planned = plan_move(project, tmp_path / "big")
    assert planned.value is None and planned.errors
    assert (project / "_csw" / "build" / "a.txt").is_file() and not is_link(project / "_csw")
