from pathlib import Path, PurePosixPath

import pytest

from csorchestrator.backends.backend import RunInfo
from csorchestrator.backends.builtin import LOCAL
from csorchestrator.backends.local import LocalBackend, LocalCode
from csorchestrator.backends.local_checkout import CheckoutRunCode, _Checkout, run_checkout
from csorchestrator.backends.local_delete import DeleteCode
from csorchestrator.domain.checkout import DIFF, RESET, STATUS, Checkout, CheckoutMode, Submodules
from csorchestrator.domain.claims import ClaimTable
from csorchestrator.domain.diagnostic import Level
from csorchestrator.domain.events import RunEvent, StepOutput
from csorchestrator.domain.plan import Plan
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import DELETE, Action
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.git import HttpToken, is_shallow
from tests.smoke.remotes import TestRepo, commit_file, git, make_test_repo

FOLDER = PurePosixPath("src/repo")


@pytest.fixture
def repo(tmp_path: Path) -> TestRepo:
    return make_test_repo(tmp_path / "remote")


class Run:
    """One action of a checkout step in ``workspace``: its result and its log."""

    def __init__(
        self,
        workspace: Path,
        step: Checkout,
        action: Action | None = None,
        token: CancellationToken | None = None,
    ) -> None:
        events: list[RunEvent] = []
        info = RunInfo(
            run_id="r",
            plan=Plan(profile=ALL, entries=()),
            workspace=workspace,
            token=token or CancellationToken(),
            publish=events.append,
            claims=ClaimTable(),
        )
        context = LocalBackend().begin(info).context(step, action or step.default)
        handler = LocalBackend(handlers=LOCAL).handler_for(step) if action == DELETE else run_checkout  # the backend's
        assert handler is not None
        self.result: Result[None] = handler(step, context)
        self.log = [e.line for e in events if isinstance(e, StepOutput)]

    @property
    def codes(self) -> list[str]:
        return [d.code for d in self.result.diagnostics]


def _step(repo: TestRepo, ref: str = "main", **fields: object) -> Checkout:
    return Checkout(id="repo", url=repo.url, ref=ref, folder=FOLDER, **fields)  # type: ignore[arg-type]


def _status_txt(workspace: Path) -> str:
    return (workspace / FOLDER / "STATUS.txt").read_text(encoding="utf-8")


def _head(workspace: Path) -> str:
    return git(workspace / FOLDER, "rev-parse", "HEAD")


# --- a missing checkout: cloned, whatever the mode ---


@pytest.mark.parametrize("mode", list(CheckoutMode))
def test_a_branch_is_cloned_on_the_branch_tracking_the_remote(
    tmp_path: Path, repo: TestRepo, mode: CheckoutMode
) -> None:
    run = Run(tmp_path, _step(repo, mode=mode))
    assert run.result.ok and run.codes == []
    assert _status_txt(tmp_path) == "tag" and _head(tmp_path) == repo.tagged
    assert git(tmp_path / FOLDER, "rev-parse", "--abbrev-ref", "main@{upstream}") == "origin/main"
    assert f"requested main: branch main @ {repo.tagged[:12]}" in run.log
    assert not [p for p in (tmp_path / "src").iterdir() if p.name != "repo"]  # no temporary folder left


def test_a_tag_and_a_commit_are_cloned_detached(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo, "v0.0.1")).result.ok
    assert _head(tmp_path) == repo.tagged and git(tmp_path / FOLDER, "branch", "--show-current") == ""
    other = tmp_path / "other"
    assert Run(other, _step(repo, repo.dev)).result.ok
    assert _head(other) == repo.dev and _status_txt(other) == "dev"


def test_a_shallow_clone_has_only_its_depth(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo, depth=1)).result.ok
    assert git(tmp_path / FOLDER, "rev-list", "--count", "HEAD") == "1"


def test_an_empty_folder_counts_as_missing(tmp_path: Path, repo: TestRepo) -> None:
    (tmp_path / FOLDER).mkdir(parents=True)
    assert Run(tmp_path, _step(repo)).result.ok and _status_txt(tmp_path) == "tag"


def test_a_ref_that_is_not_there_or_is_ambiguous_fails_before_any_clone(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo, "no-such-ref")).codes == [CheckoutRunCode.REF_NOT_FOUND]
    ambiguous = Run(tmp_path, _step(repo, "both"))
    assert ambiguous.codes == [CheckoutRunCode.REF_AMBIGUOUS]
    assert ambiguous.result.errors[0].hint == "name one: refs/heads/both or refs/tags/both"
    assert Run(tmp_path, _step(repo, "refs/tags/both")).result.ok


def test_a_remote_that_is_not_there_fails_with_gits_message(tmp_path: Path) -> None:
    run = Run(tmp_path, Checkout(id="repo", url=str(tmp_path / "nowhere.git"), ref="main", folder=FOLDER))
    assert run.codes == [CheckoutRunCode.GIT] and "ls-remote" in run.result.errors[0].message
    assert not (tmp_path / FOLDER).exists()


def test_a_stopped_clone_leaves_nothing(tmp_path: Path, repo: TestRepo) -> None:
    token = CancellationToken()
    token.cancel()
    run = Run(tmp_path, _step(repo, repo.dev), token=token)  # a commit id: no ls-remote, the clone itself stops
    assert run.codes == [LocalCode.PROCESS_INTERRUPTED]
    assert not (tmp_path / FOLDER).exists() and list((tmp_path / "src").iterdir()) == []


# --- update ---


def test_update_fast_forwards_a_clean_checkout(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    newer = repo.push_main("newer")
    run = Run(tmp_path, _step(repo))
    assert run.result.ok and _head(tmp_path) == newer and _status_txt(tmp_path) == "newer"
    assert f"moved from {repo.tagged[:12]} to {newer[:12]}" in run.log
    assert "up to date" in Run(tmp_path, _step(repo)).log


def test_update_of_a_shallow_checkout(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo, depth=1)).result.ok
    newer = repo.push_main("newer")
    assert Run(tmp_path, _step(repo, depth=1)).result.ok and _head(tmp_path) == newer


def test_update_moves_a_detached_checkout_held_by_the_remote(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo, "v0.0.1")).result.ok
    run = Run(tmp_path, _step(repo, "light"))
    assert run.result.ok and _head(tmp_path) == repo.initial


def test_update_fails_on_a_dirty_checkout_and_changes_nothing(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    (tmp_path / FOLDER / "STATUS.txt").write_text("mine", encoding="utf-8")
    run = Run(tmp_path, _step(repo, "dev"))
    assert run.codes == [CheckoutRunCode.DIRTY] and "1 modified file: STATUS.txt" in run.result.errors[0].message
    assert _status_txt(tmp_path) == "mine"


def test_update_fails_on_another_branch(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    git(tmp_path / FOLDER, "checkout", "--quiet", "-b", "feature/x")
    run = Run(tmp_path, _step(repo))
    assert run.codes == [CheckoutRunCode.OTHER_BRANCH]
    assert (
        "is branch feature/x @" in run.result.errors[0].message
        and "asks for branch main" in run.result.errors[0].message
    )
    assert Run(tmp_path, _step(repo, "v0.0.1")).codes == [CheckoutRunCode.OTHER_BRANCH]  # a branch, a tag asked


def test_update_fails_on_local_commits(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    commit_file(tmp_path / FOLDER, "MINE.txt", "mine", "mine")
    run = Run(tmp_path, _step(repo))
    assert run.codes == [CheckoutRunCode.LOCAL_COMMITS] and "1 local commit(s)" in run.result.errors[0].message


def test_update_fails_when_detached_at_a_commit_of_its_own(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo, "v0.0.1")).result.ok
    commit_file(tmp_path / FOLDER, "MINE.txt", "mine", "mine")
    assert Run(tmp_path, _step(repo, "light")).codes == [CheckoutRunCode.LOCAL_COMMITS]


def test_update_fails_when_the_remote_rewrote_the_branch(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    git(repo.work, "checkout", "--quiet", "-B", "main", repo.initial)
    commit_file(repo.work, "STATUS.txt", "rewritten", "rewritten")
    git(repo.work, "push", "--quiet", "--force", "origin", "main")
    run = Run(tmp_path, _step(repo))
    assert run.codes == [CheckoutRunCode.NOT_FAST_FORWARD] and _status_txt(tmp_path) == "tag"


def test_update_fails_on_a_checkout_of_another_repository(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    git(tmp_path / FOLDER, "remote", "set-url", "origin", "https://github.com/someone/else.git")
    assert Run(tmp_path, _step(repo)).codes == [CheckoutRunCode.OTHER_REMOTE]


def test_a_folder_that_is_not_a_checkout_fails(tmp_path: Path, repo: TestRepo) -> None:
    (tmp_path / FOLDER).mkdir(parents=True)
    (tmp_path / FOLDER / "notes.txt").write_text("mine", encoding="utf-8")
    assert Run(tmp_path, _step(repo)).codes == [CheckoutRunCode.NOT_A_CHECKOUT]
    assert Run(tmp_path, _step(repo, mode=CheckoutMode.KEEP)).codes == [CheckoutRunCode.NOT_A_CHECKOUT]


# --- keep ---


def test_keep_leaves_a_dirty_checkout_on_another_branch_with_a_warning(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    git(tmp_path / FOLDER, "checkout", "--quiet", "-b", "feature/x")
    (tmp_path / FOLDER / "STATUS.txt").write_text("mine", encoding="utf-8")
    repo.push_main("newer")
    run = Run(tmp_path, _step(repo, mode=CheckoutMode.KEEP))
    assert run.result.ok and run.codes == [CheckoutRunCode.KEPT]
    (warning,) = run.result.diagnostics
    assert warning.level is Level.WARNING
    assert warning.message == (
        f"kept as it is: branch feature/x @ {repo.tagged[:12]}, 1 modified file (the recipe asks for main)"
    )
    assert _status_txt(tmp_path) == "mine" and _head(tmp_path) == repo.tagged


def test_keep_says_nothing_when_the_checkout_is_what_the_recipe_asks(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo, "v0.0.1")).result.ok
    assert Run(tmp_path, _step(repo, "v0.0.1", mode=CheckoutMode.KEEP)).codes == []
    assert Run(tmp_path, _step(repo, "main", mode=CheckoutMode.KEEP)).codes == [CheckoutRunCode.KEPT]  # detached


def test_keep_warns_on_another_repository(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    git(tmp_path / FOLDER, "remote", "set-url", "origin", "https://github.com/someone/else.git")
    run = Run(tmp_path, _step(repo, mode=CheckoutMode.KEEP))
    assert run.result.ok and run.codes == [CheckoutRunCode.OTHER_REMOTE]


# --- reset, and the reset extra ---


def test_reset_drops_local_work_without_cloning_again(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    checkout = tmp_path / FOLDER
    (checkout / ".git" / "marker").write_text("the same repository", encoding="utf-8")  # gone if cloned again
    (checkout / ".git" / "info" / "exclude").write_text("*.o\n", encoding="utf-8")
    commit_file(checkout, "local.txt", "mine", "a local commit")
    (checkout / "STATUS.txt").write_text("mine", encoding="utf-8")
    (checkout / "untracked.txt").write_text("mine", encoding="utf-8")
    (checkout / "ignored.o").write_text("mine", encoding="utf-8")
    run = Run(tmp_path, _step(repo), action=RESET)
    assert run.result.ok and f"reset to branch main @ {repo.tagged[:12]}" in run.log
    assert _status_txt(tmp_path) == "tag" and _head(tmp_path) == repo.tagged
    assert sorted(p.name for p in checkout.iterdir()) == [".git", "STATUS.txt"]  # no local, untracked or ignored file
    assert (checkout / ".git" / "marker").exists() and not any("cloned" in line for line in run.log)


def test_reset_fetches_a_ref_that_is_not_there(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    assert Run(tmp_path, _step(repo, "dev", mode=CheckoutMode.RESET)).result.ok
    assert _status_txt(tmp_path) == "dev" and git(tmp_path / FOLDER, "rev-parse", "--abbrev-ref", "HEAD") == "dev"
    assert git(tmp_path / FOLDER, "rev-parse", "--abbrev-ref", "dev@{upstream}") == "origin/dev"
    assert Run(tmp_path, _step(repo, "v0.0.1", mode=CheckoutMode.RESET)).result.ok
    assert _head(tmp_path) == repo.tagged and git(tmp_path / FOLDER, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"


def test_reset_follows_the_remote_branch(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    pushed = repo.push_main("later")
    assert Run(tmp_path, _step(repo), action=RESET).result.ok and _head(tmp_path) == pushed


def test_a_failed_reset_keeps_the_checkout(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    (tmp_path / FOLDER / "STATUS.txt").write_text("mine", encoding="utf-8")
    assert Run(tmp_path, _step(repo, "no-such-ref", mode=CheckoutMode.RESET)).codes == [CheckoutRunCode.REF_NOT_FOUND]
    assert _status_txt(tmp_path) == "mine"


def test_reset_clones_a_folder_that_is_not_a_checkout_of_the_repository(tmp_path: Path, repo: TestRepo) -> None:
    (tmp_path / FOLDER).mkdir(parents=True)
    (tmp_path / FOLDER / "notes.txt").write_text("mine", encoding="utf-8")
    run = Run(tmp_path, _step(repo), action=RESET)
    assert run.result.ok and _status_txt(tmp_path) == "tag" and not (tmp_path / FOLDER / "notes.txt").exists()
    assert f"{tmp_path / FOLDER} is not a git checkout: cloned anew" in run.log
    git(tmp_path / FOLDER, "remote", "set-url", "origin", "https://github.com/someone/else.git")
    run = Run(tmp_path, _step(repo), action=RESET)
    assert run.result.ok and any("someone/else.git: cloned anew" in line for line in run.log)
    assert sorted(p.name for p in (tmp_path / "src").iterdir()) == ["repo"]  # nothing left aside


# --- depth ---


def test_the_full_history_of_a_shallow_checkout_is_fetched_when_asked(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo, "v0.0.1", depth=1)).result.ok and is_shallow(tmp_path / FOLDER)
    assert git(tmp_path / FOLDER, "rev-list", "--count", "HEAD") == "1"
    assert Run(tmp_path, _step(repo, "v0.0.1")).result.ok and not is_shallow(tmp_path / FOLDER)  # update
    assert git(tmp_path / FOLDER, "rev-list", "--count", "HEAD") == "2"


def test_reset_of_a_shallow_checkout_to_its_full_history(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo, depth=1)).result.ok
    assert Run(tmp_path, _step(repo, mode=CheckoutMode.RESET)).result.ok and not is_shallow(tmp_path / FOLDER)


# --- delete: the backend's, from the claims ---


def test_delete_removes_the_checkout_and_the_next_run_clones_it(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    run = Run(tmp_path, _step(repo), action=DELETE)
    assert run.result.ok and not (tmp_path / FOLDER).exists() and run.log[-1].startswith(f"deleted {tmp_path / FOLDER}")
    assert list((tmp_path / "src").iterdir()) == []  # nothing left aside
    again = Run(tmp_path, _step(repo), action=DELETE)
    assert again.result.ok and again.log == [f"{tmp_path / FOLDER}: not there"]
    assert Run(tmp_path, _step(repo)).result.ok and _status_txt(tmp_path) == "tag"


# --- the read-only extras ---


def test_status_and_diff_show_the_checkout_and_change_nothing(tmp_path: Path, repo: TestRepo) -> None:
    assert Run(tmp_path, _step(repo)).result.ok
    (tmp_path / FOLDER / "STATUS.txt").write_text("mine\n", encoding="utf-8")
    status = Run(tmp_path, _step(repo), action=STATUS)
    assert status.result.ok and f"origin: {repo.url}" in status.log
    assert "upstream origin/main: 0 ahead, 0 behind" in status.log and "  STATUS.txt" in status.log
    diff = Run(tmp_path, _step(repo), action=DIFF)
    assert diff.result.ok and " M STATUS.txt" in diff.log and "+mine" in diff.log
    assert diff.log[-1] == f"in your diff tool: git -C {tmp_path / FOLDER} difftool"
    assert _status_txt(tmp_path) == "mine\n"


@pytest.mark.parametrize("action", [STATUS, DIFF])
def test_the_read_only_extras_of_a_missing_checkout_warn(tmp_path: Path, repo: TestRepo, action: Action) -> None:
    run = Run(tmp_path, _step(repo), action=action)
    assert run.result.ok and run.codes == [CheckoutRunCode.MISSING] and not (tmp_path / FOLDER).exists()


# --- the token of a private repository ---


# --- submodules ---


class SuperRepo:
    """A bare ``origin`` whose ``main`` pins two submodules, ``ext/a`` and ``ext/b`` (each with ``FILE.txt``,
    ``a1`` / ``b1``); ``pin`` moves one to a new commit of its own."""

    def __init__(self, root: Path) -> None:
        self.subs: dict[str, Path] = {}
        for name in ("a", "b"):
            sub = make_test_repo(root / name)
            git(sub.work, "checkout", "--quiet", "main")
            commit_file(sub.work, "FILE.txt", f"{name}1", f"{name}1")
            git(sub.work, "push", "--quiet", "origin", "main")
            self.subs[name] = sub.work
        self.origin = make_test_repo(root / "super-remote")
        self.work = self.origin.work
        git(self.work, "checkout", "--quiet", "main")
        for name in ("a", "b"):
            git(self.work, "submodule", "--quiet", "add", str(root / name / "origin.git"), f"ext/{name}")
        git(self.work, "commit", "--quiet", "-m", "submodules")
        git(self.work, "push", "--quiet", "origin", "main")

    def pin(self, name: str, text: str) -> None:
        commit_file(self.subs[name], "FILE.txt", text, text)
        git(self.subs[name], "push", "--quiet", "origin", "main")
        module = self.work / "ext" / name
        git(module, "pull", "--quiet", "origin", "main")
        git(self.work, "commit", "--quiet", "-am", f"pin {text}")
        git(self.work, "push", "--quiet", "origin", "main")


@pytest.fixture
def modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SuperRepo:
    for key, value in {"COUNT": "1", "KEY_0": "protocol.file.allow", "VALUE_0": "always"}.items():
        monkeypatch.setenv(f"GIT_CONFIG_{key}", value)  # submodules from local paths (git 2.38.1 and later)
    return SuperRepo(tmp_path / "remotes")


def _module(workspace: Path, name: str) -> str | None:
    file = workspace / FOLDER / "ext" / name / "FILE.txt"
    return file.read_text(encoding="utf-8") if file.exists() else None


def _with_modules(modules: SuperRepo, **fields: object) -> Checkout:
    return Checkout(id="repo", url=modules.origin.url, ref="main", folder=FOLDER, **fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("submodules", "seen"),
    [
        (Submodules.NONE, (None, None)),
        (Submodules.ALL, ("a1", "b1")),
        ((PurePosixPath("ext/b"),), (None, "b1")),
    ],
)
def test_a_clone_brings_the_chosen_submodules_at_their_pins(
    tmp_path: Path, modules: SuperRepo, submodules: object, seen: tuple[str | None, str | None]
) -> None:
    workspace = tmp_path / "w"
    run = Run(workspace, _with_modules(modules, submodules=submodules, depth=1))
    assert run.result.ok, run.result.diagnostics
    assert (_module(workspace, "a"), _module(workspace, "b")) == seen
    assert any(line.startswith("submodules ") for line in run.log) is (submodules is not Submodules.NONE)


def test_update_moves_the_submodules_to_their_new_pins(tmp_path: Path, modules: SuperRepo) -> None:
    workspace = tmp_path / "w"
    assert Run(workspace, _with_modules(modules, submodules=Submodules.ALL)).result.ok
    modules.pin("a", "a2")
    assert Run(workspace, _with_modules(modules, submodules=Submodules.ALL)).result.ok
    assert (_module(workspace, "a"), _module(workspace, "b")) == ("a2", "b1")


def test_a_dirty_submodule_is_local_work(tmp_path: Path, modules: SuperRepo) -> None:
    workspace = tmp_path / "w"
    assert Run(workspace, _with_modules(modules, submodules=Submodules.ALL)).result.ok
    (workspace / FOLDER / "ext" / "a" / "FILE.txt").write_text("mine", encoding="utf-8")
    modules.pin("a", "a2")
    assert Run(workspace, _with_modules(modules, submodules=Submodules.ALL)).codes == [CheckoutRunCode.DIRTY]
    kept = Run(workspace, _with_modules(modules, submodules=Submodules.ALL, mode=CheckoutMode.KEEP))
    assert kept.result.ok and _module(workspace, "a") == "mine"


def test_reset_drops_the_local_work_of_the_submodules(tmp_path: Path, modules: SuperRepo) -> None:
    workspace = tmp_path / "w"
    assert Run(workspace, _with_modules(modules, submodules=Submodules.ALL)).result.ok
    module = workspace / FOLDER / "ext" / "a"
    (module / "FILE.txt").write_text("mine", encoding="utf-8")
    (module / "untracked.txt").write_text("mine", encoding="utf-8")
    git(module, "checkout", "--quiet", "-b", "feature/x")
    modules.pin("b", "b2")
    run = Run(workspace, _with_modules(modules, submodules=Submodules.ALL), action=RESET)
    assert run.result.ok, run.result.diagnostics
    assert (_module(workspace, "a"), _module(workspace, "b")) == ("a1", "b2")
    assert not (module / "untracked.txt").exists()
    assert git(workspace / FOLDER, "status", "--porcelain") == ""


def _auth(tmp_path: Path, url: str, secret: str | None) -> HttpToken | None:
    step = Checkout(id="repo", url=url, ref="main", folder=FOLDER, secret=secret)
    info = RunInfo(
        run_id="r",
        plan=Plan(profile=ALL, entries=()),
        workspace=tmp_path,
        token=CancellationToken(),
        publish=lambda event: None,
        claims=ClaimTable(),
    )
    return _Checkout(step, LocalBackend().begin(info).context(step, step.default)).git.auth


def test_the_token_comes_from_the_environment_for_https_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CS_TEST_TOKEN", "s3cret")
    https = "https://github.com/cscosine/private.git"
    assert _auth(tmp_path, https, "CS_TEST_TOKEN") == HttpToken("github.com", "s3cret")
    assert _auth(tmp_path, "git@github.com:cscosine/private.git", "CS_TEST_TOKEN") is None  # SSH: the user's keys
    assert _auth(tmp_path, https, None) is None
    monkeypatch.delenv("CS_TEST_TOKEN")
    assert _auth(tmp_path, https, "CS_TEST_TOKEN") is None


# --- a checkout of the developer's ---


def test_your_own_checkout_is_used_as_it_is_never_cloned_reset_or_deleted(tmp_path: Path, repo: TestRepo) -> None:
    mine = tmp_path / "mine"
    step = _step(repo, local_path=mine, mode=CheckoutMode.KEEP)
    missing = Run(tmp_path, step)
    assert missing.codes == [CheckoutRunCode.LOCAL_PATH] and not mine.exists()
    git(tmp_path, "clone", "--quiet", str(repo.origin), str(mine))
    (mine / "STATUS.txt").write_text("mine", encoding="utf-8")
    run = Run(tmp_path, step)
    assert run.result.ok and run.codes == [CheckoutRunCode.KEPT] and f"your own checkout: {mine}" in run.log
    assert Run(tmp_path, step, action=RESET).codes == [CheckoutRunCode.LOCAL_PATH]
    assert Run(tmp_path, step, action=DELETE).codes == [DeleteCode.NOTHING]
    assert (mine / "STATUS.txt").read_text(encoding="utf-8") == "mine" and not (tmp_path / FOLDER).exists()
