import base64
import threading
from pathlib import Path

import pytest

from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.git import (
    Ambiguous,
    Git,
    GitFailed,
    HttpToken,
    RefKind,
    RemoteRef,
    RepoUrl,
    is_commit_id,
    normalise_url,
    parse_status,
    public_url,
    web_url,
)
from csorchestrator.foundation.process import Exited, Stopped
from csorchestrator.foundation.stream import Stream
from tests.smoke.remotes import TestRepo, commit_file, git, make_test_repo


@pytest.fixture
def repo(tmp_path: Path) -> TestRepo:
    return make_test_repo(tmp_path / "repos")


def _git() -> Git:
    return Git(CancellationToken())


def _clone(repo: TestRepo, folder: Path, ref: str = "main") -> Git:
    """A checkout of ``ref`` (a branch) with an upstream, as the checkout step makes it."""
    g = _git()
    assert g.init(folder) is None and g.remote_add(folder, repo.url) is None
    assert g.fetch(folder, f"+refs/heads/{ref}:refs/remotes/origin/{ref}") is None
    assert g.checkout(folder, f"origin/{ref}", branch=ref) is None
    assert g.set_upstream(folder, ref, f"origin/{ref}") is None
    return g


# --- the remote ---


def test_ls_remote_branches_and_tags(repo: TestRepo) -> None:
    g = _git()
    assert g.ls_remote(repo.url, "main") == RemoteRef("main", RefKind.BRANCH, repo.tagged)
    assert g.ls_remote(repo.url, "dev") == RemoteRef("dev", RefKind.BRANCH, repo.dev)
    assert g.ls_remote(repo.url, "v0.0.1") == RemoteRef("v0.0.1", RefKind.TAG, repo.tagged)  # peeled
    assert g.ls_remote(repo.url, "light") == RemoteRef("light", RefKind.TAG, repo.initial)
    assert g.ls_remote(repo.url, "both") == Ambiguous("both")
    assert g.ls_remote(repo.url, "refs/tags/both") == RemoteRef("both", RefKind.TAG, repo.tagged)
    assert g.ls_remote(repo.url, "refs/heads/both") == RemoteRef("both", RefKind.BRANCH, repo.tagged)
    assert g.ls_remote(repo.url, "nothing") is None
    assert g.ls_remote(repo.url, "ain") is None  # ls-remote matches by suffix: not here
    assert g.ls_remote(repo.url, repo.dev) == RemoteRef(repo.dev, RefKind.COMMIT, repo.dev)


def test_ls_remote_tags(repo: TestRepo) -> None:
    g = _git()
    assert g.ls_remote_tags(repo.url, "v0*") == {"v0.0.1": repo.tagged}  # peeled, once
    assert g.ls_remote_tags(repo.url, "light") == {"light": repo.initial}
    assert g.ls_remote_tags(repo.url, "no*") == {}
    assert isinstance(g.ls_remote_tags(repo.url + "x", "v*"), GitFailed)


def test_ls_remote_of_a_missing_remote(tmp_path: Path) -> None:
    failed = _git().ls_remote(str(tmp_path / "missing.git"), "main")
    assert isinstance(failed, GitFailed) and failed.code == 128 and failed.command[:2] == ("git", "ls-remote")
    assert failed.describe().startswith("git ls-remote ") and "exit code 128" in failed.describe()


def test_git_not_installed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    failed = _git().ls_remote("anything", "main")
    assert isinstance(failed, GitFailed) and failed.code is None
    assert "git could not be started" in failed.describe()


def test_stopped(repo: TestRepo) -> None:
    token = CancellationToken()
    token.cancel()
    assert isinstance(Git(token).ls_remote(repo.url, "main"), Stopped)


# --- a local repository ---


def test_clone_status_and_the_output_shown(repo: TestRepo, tmp_path: Path) -> None:
    folder = tmp_path / "checkout"
    shown: list[tuple[str, Stream]] = []
    lock = threading.Lock()

    def on_line(line: str, stream: Stream) -> None:
        with lock:
            shown.append((line, stream))

    g = Git(CancellationToken(), on_line=on_line)
    assert g.init(folder) is None and g.remote_add(folder, repo.url) is None
    assert g.remote_url(folder) == repo.url and g.remote_url(folder, "upstream") is None
    assert g.fetch(folder, "+refs/heads/main:refs/remotes/origin/main", depth=1) is None
    assert any("main" in line for line, _ in shown)  # fetch's progress went to the log
    assert g.checkout(folder, "origin/main", branch="main") is None
    assert g.set_upstream(folder, "main", "origin/main") is None
    assert (folder / "STATUS.txt").read_text() == "tag"
    state = g.status(folder)
    assert not isinstance(state, GitFailed | Stopped)
    assert (state.commit, state.branch, state.upstream, state.ahead, state.behind) == (
        repo.tagged,
        "main",
        "origin/main",
        0,
        0,
    )
    assert not state.dirty


def test_status_dirty_ahead_behind_detached(repo: TestRepo, tmp_path: Path) -> None:
    folder = tmp_path / "checkout"
    g = _clone(repo, folder)
    commit_file(folder, "LOCAL.txt", "local", "local")  # ahead 1
    new = repo.push_main("newer")
    assert g.fetch(folder, "+refs/heads/main:refs/remotes/origin/main") is None  # behind 1
    (folder / "STATUS.txt").write_text("changed")
    (folder / "untracked.txt").write_text("new")
    git(folder, "mv", "LOCAL.txt", "MOVED.txt")
    state = g.status(folder)
    assert not isinstance(state, GitFailed | Stopped)
    assert (state.ahead, state.behind) == (1, 1) and state.dirty
    assert set(state.changes) == {"STATUS.txt", "untracked.txt", "MOVED.txt"}
    assert state.untracked == ("untracked.txt",)

    assert g.is_ancestor(folder, repo.tagged, new) is True
    assert g.is_ancestor(folder, new, repo.tagged) is False
    assert g.rev_parse(folder, "origin/main") == new and g.rev_parse(folder, "nothing") is None

    git(folder, "stash", "--include-untracked")
    assert g.checkout(folder, repo.tagged) is None
    state = g.status(folder)
    assert not isinstance(state, GitFailed | Stopped)
    assert state.branch is None and state.commit == repo.tagged and not state.dirty


def test_tags_at(repo: TestRepo, tmp_path: Path) -> None:
    folder = tmp_path / "checkout"
    g = _clone(repo, folder)
    assert g.fetch(folder, "+refs/tags/*:refs/tags/*") is None
    assert set(g.tags_at(folder, repo.tagged)) == {"v0.0.1", "both"}  # type: ignore[arg-type]
    assert g.tags_at(folder, repo.initial) == ("light",)


def test_a_new_repository_and_failures(tmp_path: Path) -> None:
    g = _git()
    folder = tmp_path / "empty"
    assert g.init(folder) is None
    state = g.status(folder)
    assert not isinstance(state, GitFailed | Stopped) and state.commit is None and state.branch is not None
    assert isinstance(g.rev_parse(tmp_path, "HEAD"), GitFailed)  # not a repository
    assert isinstance(g.status(tmp_path), GitFailed)
    assert isinstance(g.remote_url(tmp_path), GitFailed)
    assert isinstance(g.tags_at(tmp_path, "HEAD"), GitFailed)
    assert isinstance(g.is_ancestor(tmp_path, "a", "b"), GitFailed)
    assert isinstance(g.checkout(folder, "nothing"), GitFailed)
    assert isinstance(g.fetch(folder, "main"), GitFailed)  # no origin
    assert isinstance(g.remote_add(tmp_path, "x"), GitFailed)
    assert isinstance(g.set_upstream(folder, "main", "origin/main"), GitFailed)
    (tmp_path / "file").write_text("")
    assert isinstance(g.init(tmp_path / "file" / "below"), GitFailed)


def test_parse_status_conflicts_and_renames() -> None:
    text = "\0".join(
        [
            "# branch.oid (initial)",
            "# branch.head (detached)",
            "2 R. N... 100644 100644 100644 a b R100 new name.txt",
            "old name.txt",
            "u UU N... 100644 100644 100644 100644 a b c both.txt",
            "",
        ]
    )
    state = parse_status(text)
    assert state.commit is None and state.branch is None and state.upstream is None
    assert state.changes == ("new name.txt", "both.txt")


# --- addresses and credentials ---


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:cscosine/csCore.git",
        "git@GitHub.com:cscosine/csCore",
        "ssh://git@github.com/cscosine/csCore.git",
        "https://github.com/cscosine/csCore",
        "https://github.com/cscosine/csCore.git/",
        "https://x-access-token:secret@github.com/cscosine/csCore.git",
    ],
)
def test_normalise_url(url: str) -> None:
    assert normalise_url(url) == RepoUrl("github.com", "cscosine/csCore")
    assert normalise_url(url).describe() == "github.com/cscosine/csCore"


def test_normalise_a_local_url(tmp_path: Path) -> None:
    local = RepoUrl("", str(tmp_path.resolve()))
    assert normalise_url(str(tmp_path)) == local and normalise_url(f"file://{tmp_path}") == local
    assert normalise_url(tmp_path.as_uri()) == local  # file:///C:/... on Windows
    assert normalise_url(f"file://localhost{tmp_path.as_uri().removeprefix('file://')}") == local
    assert local.describe() == str(tmp_path.resolve())


def test_is_commit_id() -> None:
    assert is_commit_id("0" * 40) and not is_commit_id("main") and not is_commit_id("0" * 39)


def test_a_token_is_a_header_never_an_argument(repo: TestRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    token = HttpToken("github.com", "s3cret")
    env = token.environment()
    assert env["GIT_CONFIG_KEY_0"] == env["GIT_CONFIG_KEY_1"] == "http.https://github.com/.extraheader"
    assert env["GIT_CONFIG_VALUE_0"] == ""  # clears a header already there
    assert base64.b64decode(env["GIT_CONFIG_VALUE_1"].split()[-1]).decode() == "x-access-token:s3cret"

    seen: dict[str, object] = {}

    def fake_run_process(command: object, on_line: object, stop: object, **kwargs: object) -> object:
        seen["command"], seen["env"] = command, kwargs["env"]
        return Exited(0)

    monkeypatch.setattr("csorchestrator.foundation.git.run_process", fake_run_process)
    assert Git(CancellationToken(), auth=token).run(["fetch", "origin"]) == ()
    assert "s3cret" not in " ".join(seen["command"])  # type: ignore[arg-type]
    environment = seen["env"]
    assert isinstance(environment, dict)
    assert environment["GIT_TERMINAL_PROMPT"] == "0" and environment["GIT_CONFIG_COUNT"] == "2"
    Git(CancellationToken()).run(["fetch"])
    without = seen["env"]
    assert isinstance(without, dict) and without.get("GIT_CONFIG_KEY_0") != environment["GIT_CONFIG_KEY_0"]


def test_the_web_address_of_a_repository(tmp_path: Path) -> None:
    for ssh in ("git@github.com:me", "ssh://git@github.com/me"):
        assert web_url(ssh) == "https://github.com/me"
    assert web_url("https://github.com/me/") == "https://github.com/me"
    assert web_url(str(tmp_path)) == tmp_path.resolve().as_uri() == web_url(tmp_path.resolve().as_uri())


def test_the_address_written_for_others(tmp_path: Path) -> None:
    """No token, no folder of this machine."""
    for url in ("git@github.com:me/fmt.git", "https://me:secret@github.com/me/fmt.git", "https://github.com/me/fmt"):
        assert public_url(url) == "https://github.com/me/fmt"
    assert public_url(str(tmp_path)) is None and public_url(tmp_path.as_uri()) is None


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        (
            (
                "git@github.com: Permission denied (publickey).",
                "fatal: Could not read from remote repository.",
                "",
                "Please make sure you have the correct access rights",
                "and the repository exists.",
            ),
            "git@github.com: Permission denied (publickey).",
        ),
        (("fatal: Could not read from remote repository.",), "fatal: Could not read from remote repository."),
        (("remote: Repository not found.", "fatal: repository 'x' not found"), "fatal: repository 'x' not found"),
        (
            ("error: the local changes would be lost", "Please commit them", "Aborting"),
            "error: the local changes would be lost",
        ),
        (("something else", ""), "something else"),
        ((), "no output"),
    ],
)
def test_the_reason_of_a_failure(output: tuple[str, ...], reason: str) -> None:
    failed = GitFailed(("git", "ls-remote", "url", "main"), 128, output)
    assert failed.describe() == f"git ls-remote url failed (exit code 128): {reason}"
