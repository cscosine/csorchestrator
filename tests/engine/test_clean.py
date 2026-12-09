import os
from pathlib import Path

import pytest

from csorchestrator.engine.clean import (
    STATE,
    Area,
    CleanCode,
    apply_clean,
    delete_aside,
    move_aside_plan,
    plan_clean,
)
from tests.smoke.remotes import TestRepo, commit_file, git, make_test_repo


@pytest.fixture
def repo(tmp_path: Path) -> TestRepo:
    return make_test_repo(tmp_path / "remote")


def _clone(repo: TestRepo, workspace: Path, name: str) -> Path:
    folder = workspace / "src" / name
    folder.parent.mkdir(parents=True, exist_ok=True)
    git(workspace, "clone", "--quiet", str(repo.origin), str(folder))
    return folder


def _workspace(tmp_path: Path, repo: TestRepo) -> Path:
    """Three checkouts (one with a modified file, one with a commit on no remote ref), a build folder, a run."""
    workspace = tmp_path / "w"
    _clone(repo, workspace, "clean")
    (_clone(repo, workspace, "dirty") / "STATUS.txt").write_text("mine", encoding="utf-8")
    commit_file(_clone(repo, workspace, "nested/ahead"), "local.txt", "mine", "a local commit")
    (workspace / "build" / "x").mkdir(parents=True)
    (workspace / "build" / "x" / "out.o").write_bytes(b"0" * 2000)
    (workspace / STATE / "runs" / "r1").mkdir(parents=True)
    return workspace


def _relative(paths: object) -> list[str]:
    return [p.path.as_posix() for p in paths]  # type: ignore[attr-defined]


def test_src_keeps_the_checkouts_with_work_found_nowhere_else(tmp_path: Path, repo: TestRepo) -> None:
    workspace = _workspace(tmp_path, repo)
    plan = plan_clean(workspace, Area.SRC).value
    assert plan is not None
    assert _relative(plan.doomed) == ["src/clean"]
    assert [(k.path.as_posix(), k.why) for k in plan.kept] == [
        ("src/dirty", "1 modified or untracked file"),
        (
            "src/nested/ahead",
            f"commit {git(workspace / 'src/nested/ahead', 'rev-parse', 'HEAD')[:12]} is on no branch"
            " or tag of its remote",
        ),
    ]
    dirty, ahead = plan.kept
    assert (dirty.modified, dirty.untracked, dirty.commits) == (("STATUS.txt",), (), ())
    assert ahead.modified == ahead.untracked == () and [c.split(" ", 1)[1] for c in ahead.commits] == ["a local commit"]
    assert plan.lines()[0].startswith(f"delete the checkouts (src) of {workspace}, ")
    done = apply_clean(plan)
    assert done.value == 1 and [d.code for d in done.diagnostics] == [CleanCode.KEPT, CleanCode.KEPT]
    assert sorted(p.name for p in (workspace / "src").iterdir()) == ["dirty", "nested"]
    assert [p.name for p in (workspace / "src" / "nested").iterdir()] == ["ahead"]
    assert (workspace / "build" / "x" / "out.o").exists()


def test_discard_deletes_a_kept_checkout(tmp_path: Path, repo: TestRepo) -> None:
    workspace = _workspace(tmp_path, repo)
    plan = plan_clean(workspace, Area.SRC, discard=[Path("src/dirty"), Path("src/nested/ahead")]).value
    assert plan is not None and _relative(plan.doomed) == ["src/clean", "src/dirty", "src/nested"] and not plan.kept
    unknown = plan_clean(workspace, Area.SRC, discard=[Path("src/nothing")])
    assert [d.code for d in unknown.errors] == [CleanCode.UNKNOWN_DISCARD]


def test_all_keeps_the_history_unless_asked(tmp_path: Path, repo: TestRepo) -> None:
    workspace = _workspace(tmp_path, repo)
    plan = plan_clean(workspace, Area.ALL).value
    assert plan is not None and _relative(plan.doomed) == ["build", "src/clean"]
    assert plan.doomed[0].size == 2000 and "  build  2.0 kB" in plan.lines()
    assert apply_clean(plan).value == 2 and (workspace / STATE / "runs" / "r1").is_dir()
    everything = plan_clean(workspace, Area.ALL, history=True).value
    assert everything is not None and _relative(everything.doomed) == [".csorchestrator"]


def test_a_link_is_deleted_not_what_it_points_to(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep.txt").write_text("mine", encoding="utf-8")
    workspace = tmp_path / "w"
    (workspace / "src").mkdir(parents=True)
    try:
        os.symlink(target, workspace / "src" / "link", target_is_directory=True)
    except OSError:
        pytest.skip("no symbolic links here (Windows without the privilege)")
    plan = plan_clean(workspace, Area.SRC).value
    assert plan is not None and _relative(plan.doomed) == ["src/link"]
    assert apply_clean(plan).value == 1 and (target / "keep.txt").exists()


def test_nothing_to_clean(tmp_path: Path) -> None:
    plan = plan_clean(tmp_path / "w", Area.SRC).value
    assert (
        plan is not None
        and plan.doomed == ()
        and plan.lines() == [f"nothing to delete in the checkouts (src) of {tmp_path / 'w'}"]
    )


def test_a_place_that_cannot_be_moved_is_reported_and_the_others_deleted(
    tmp_path: Path, repo: TestRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _workspace(tmp_path, repo)
    plan = plan_clean(workspace, Area.ALL).value
    assert plan is not None
    real = os.replace

    def locked(source: object, target: object) -> None:
        if Path(str(source)).name == "build":
            raise PermissionError("in use")
        real(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "replace", locked)
    done = apply_clean(plan)
    assert [d.code for d in done.errors] == [CleanCode.FAILED] and "cannot delete" in done.errors[0].message
    assert (workspace / "build" / "x" / "out.o").exists() and not (workspace / "src" / "clean").exists()


def test_the_areas_of_cscmake(tmp_path: Path) -> None:
    """build, install, deploy: their folders' content; a git folder in a build (a CMake download) is output too."""
    workspace = tmp_path / "w"
    for area in ("build", "install", "deploy"):
        (workspace / area / "v1" / "lib").mkdir(parents=True)
        (workspace / area / "v1" / "lib" / "a.txt").write_text("x")
    (workspace / "build" / "v1" / "_deps" / "dep" / ".git").mkdir(parents=True)
    (workspace / "src" / "kept").mkdir(parents=True)
    plan = plan_clean(workspace, Area.BUILD).value
    assert plan is not None and _relative(plan.doomed) == ["build/v1"] and plan.kept == ()
    assert plan.lines()[0].startswith(f"delete the build folders (build) of {workspace}")
    assert apply_clean(plan).value == 1
    assert not (workspace / "build" / "v1").exists() and (workspace / "install" / "v1").exists()
    assert (workspace / "build").is_dir()  # the area's folder stays, empty
    plan = plan_clean(workspace, Area.INSTALL, busy=[workspace / "install" / "v1"]).value
    assert plan is not None and plan.doomed == ()  # being deleted already: left out


def test_moved_aside_at_once_deleted_later(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = tmp_path / "w"
    (workspace / "deploy" / "app").mkdir(parents=True)
    plan = plan_clean(workspace, Area.DEPLOY).value
    assert plan is not None
    moved = move_aside_plan(plan)
    [aside] = moved.asides
    assert not moved.failed and not (workspace / "deploy" / "app").exists() and aside.exists()
    assert aside.parent == workspace / "deploy" and aside.name.startswith(".app.deleted-")

    def fails(path: Path) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr("csorchestrator.engine.clean.delete_path", fails)
    failed = delete_aside(workspace, moved.asides)
    assert [d.code for d in failed.errors] == [CleanCode.FAILED]
    assert failed.errors[0].message.startswith(f"deploy/{aside.name} (moved aside) not deleted")
    monkeypatch.undo()
    again = plan_clean(workspace, Area.DEPLOY).value  # the next clean of the area deletes it
    assert again is not None and _relative(again.doomed) == [f"deploy/{aside.name}"]
