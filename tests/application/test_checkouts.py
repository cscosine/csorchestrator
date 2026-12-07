"""What the preview of a checkout says the next run does, from the local state only."""

from pathlib import Path, PurePosixPath

import pytest

from csorchestrator.application.checkouts import (
    Origin,
    Source,
    Verdict,
    checkout_states,
    checkout_view,
    depth_text,
    next_run,
)
from csorchestrator.domain.checkout import Checkout, CheckoutMode, Submodules
from tests.smoke.remotes import TestRepo, commit_file, git, make_test_repo

FOLDER = PurePosixPath("src/repo")


@pytest.fixture
def repo(tmp_path: Path) -> TestRepo:
    return make_test_repo(tmp_path / "remote")


def _step(repo: TestRepo, ref: str = "main", **fields: object) -> Checkout:
    return Checkout(id="repo", url=repo.url, ref=ref, folder=FOLDER, **fields)  # type: ignore[arg-type]


def _next(workspace: Path, step: Checkout) -> str:
    (state,) = checkout_states([step], workspace)
    return next_run(state).text


def _clone(repo: TestRepo, workspace: Path, *args: str) -> Path:
    folder = workspace / FOLDER
    git(workspace, "clone", "--quiet", *args, repo.origin.as_uri(), str(folder))  # file://: --depth applies
    return folder


def test_missing_your_own_and_unreadable(tmp_path: Path, repo: TestRepo) -> None:
    assert _next(tmp_path, _step(repo, depth=1)) == "clone main, the last commit"
    mine = _step(repo, local_path=tmp_path / "mine", mode=CheckoutMode.KEEP)
    assert _next(tmp_path, mine) == "fails: not a git checkout"
    _clone(repo, tmp_path)
    (tmp_path / FOLDER / ".git" / "HEAD").write_text("garbage", encoding="utf-8")
    assert _next(tmp_path, _step(repo)).startswith("git cannot read it: ")


def test_update(tmp_path: Path, repo: TestRepo) -> None:
    folder = _clone(repo, tmp_path)
    assert _next(tmp_path, _step(repo)) == "fetch, then fast-forward branch main"
    assert _next(tmp_path, _step(repo, "dev")).startswith("fails: on branch main, the recipe asks for dev")
    commit_file(folder, "local.txt", "mine", "a local commit")
    assert _next(tmp_path, _step(repo)).startswith("fails: 1 local commit(s) not on the remote")
    (folder / "STATUS.txt").write_text("mine", encoding="utf-8")
    assert _next(tmp_path, _step(repo)) == "fails: 1 modified file (keep builds them, reset drops them)"
    (state,) = checkout_states([_step(repo)], tmp_path)
    assert next_run(state).verdict is Verdict.FAILS
    git(folder, "checkout", "--quiet", "--force", "--detach", "v0.0.1")
    assert _next(tmp_path, _step(repo, "v0.0.1")) == "fetch v0.0.1: already at it here"
    assert _next(tmp_path, _step(repo, "light")) == "fetch light and move to it"
    assert _next(tmp_path, _step(repo, "dev")).startswith("fails: detached, the recipe asks for branch dev")


def test_keep_and_reset(tmp_path: Path, repo: TestRepo) -> None:
    folder = _clone(repo, tmp_path)
    assert _next(tmp_path, _step(repo, mode=CheckoutMode.KEEP)) == "kept as it is, no network"
    (folder / "STATUS.txt").write_text("mine", encoding="utf-8")
    assert _next(tmp_path, _step(repo, "dev", mode=CheckoutMode.KEEP)) == (
        "kept as it is, no network; a warning: not on dev, 1 modified file"
    )
    assert _next(tmp_path, _step(repo, mode=CheckoutMode.RESET)) == (
        "reset to main, fetching only what is missing; drops 1 modified file"
    )


def test_the_preview_shows_the_recipes_values_a_choice_changed(tmp_path: Path, repo: TestRepo) -> None:
    _clone(repo, tmp_path, "--depth", "1", "--branch", "v0.0.1")
    recipe = _step(repo, depth=1)
    chosen = _step(repo, "v0.0.1", mode=CheckoutMode.KEEP)
    (state,) = checkout_states([chosen], tmp_path)
    view = checkout_view(state, recipe)
    assert view.lines() == [
        f"repository: {repo.url}",
        "ref: v0.0.1 (recipe: main)",
        "depth: the full history (recipe: the last commit)",
        "mode: keep (recipe: update)",
        "folder: src/repo",
        f"on disk: detached @ {repo.tagged[:12]} (tag both, v0.0.1), shallow, no modified files",
        "next run: kept as it is, no network",
    ]
    assert [s.name for s in view.changed] == ["ref", "depth", "mode"] and view.next_run.verdict is Verdict.OK
    here = checkout_view(state, recipe, {"mode": Origin(Source.HERE, "chosen here")})
    assert here.lines()[3] == "mode: keep (chosen here; recipe: update)"
    assert depth_text(3) == "the last 3 commits"


def test_the_preview_names_the_submodules_a_checkout_brings(tmp_path: Path, repo: TestRepo) -> None:
    step = _step(repo, submodules=(PurePosixPath("ext/a"), PurePosixPath("ext/b")))
    (state,) = checkout_states([step], tmp_path)
    assert checkout_view(state, step).lines()[3] == "submodules: ext/a, ext/b"
    (state,) = checkout_states([_step(repo, submodules=Submodules.ALL)], tmp_path)
    assert "submodules: all" in checkout_view(state, state.step).lines()
    (state,) = checkout_states([_step(repo)], tmp_path)
    assert not any(line.startswith("submodules") for line in checkout_view(state, state.step).lines())
