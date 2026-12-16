"""Checkouts of a real repository on GitHub, ``cscosine/csOrchestratorTestRepo`` (public): what the tests on local
repositories (``test_local_checkout.py``) do not cover, the transports and their credentials. The repository is only
read; its commits are fixed: "initial commit", "second commit" (``main``, ``v0.0.1``), "dev commit" (``dev``)."""

import os
import shlex
from pathlib import Path

import pytest

from csorchestrator.backends.local_checkout import CheckoutRunCode
from csorchestrator.domain.checkout import Checkout
from csorchestrator.foundation.git import is_shallow
from tests.backends.test_local_checkout import FOLDER, Run
from tests.smoke.remotes import git

HTTPS = "https://github.com/cscosine/csOrchestratorTestRepo.git"
SSH = "git@github.com:cscosine/csOrchestratorTestRepo.git"
NOT_THERE = "https://github.com/cscosine/csOrchestratorTestRepo-not-there.git"
"""GitHub answers as for a private repository: it does not say which."""
SECOND = "7f297930b7214200329640db5150b8e4924a2523"
DEV = "c98b92d8dd117cbff15ac51715dc9401983a73d3"
SECRET = "ACTIONS_ORG_ACCESS"
"""The organisation's token, in CI's environment (not in a pull request of a fork)."""

pytestmark = pytest.mark.git


@pytest.fixture(autouse=True)
def _no_credential_of_this_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nor of the repository the tests run in: on a runner, the one ``actions/checkout`` left its token in."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for asking in ("GIT_ASKPASS", "SSH_ASKPASS"):
        monkeypatch.delenv(asking, raising=False)


def _step(url: str = HTTPS, ref: str = "main", *, depth: int | None = None, secret: str | None = None) -> Checkout:
    return Checkout(id="repo", url=url, ref=ref, folder=FOLDER, depth=depth, secret=secret)


def _head(workspace: Path) -> str:
    return git(workspace / FOLDER, "rev-parse", "HEAD")


def _said(run: Run) -> str:
    return "\n".join((*run.log, *(d.message for d in run.result.diagnostics)))


def test_a_shallow_tag_then_its_history(tmp_path: Path) -> None:
    shallow = Run(tmp_path, _step(ref="v0.0.1", depth=1))
    assert shallow.result.ok, _said(shallow)
    assert _head(tmp_path) == SECOND and is_shallow(tmp_path / FOLDER)
    assert git(tmp_path / FOLDER, "rev-list", "--count", "HEAD") == "1"
    whole = Run(tmp_path, _step(ref="v0.0.1"))
    assert whole.result.ok, _said(whole)
    assert not is_shallow(tmp_path / FOLDER) and git(tmp_path / FOLDER, "rev-list", "--count", "HEAD") == "2"


def test_a_branch_a_commit_and_a_ref_that_is_not_there(tmp_path: Path) -> None:
    branch = Run(tmp_path / "branch", _step(ref="dev"))
    assert branch.result.ok and _head(tmp_path / "branch") == DEV, _said(branch)
    by_id = Run(tmp_path / "commit", _step(ref=SECOND, depth=1))
    assert by_id.result.ok and _head(tmp_path / "commit") == SECOND, _said(by_id)
    missing = Run(tmp_path / "missing", _step(ref="v9.9.9"))
    assert missing.codes == [CheckoutRunCode.REF_NOT_FOUND]


def test_a_repository_refused_without_a_token(tmp_path: Path) -> None:
    """It fails at once, no password asked."""
    refused = Run(tmp_path, _step(NOT_THERE))
    assert refused.codes == [CheckoutRunCode.GIT] and not (tmp_path / FOLDER).exists()
    assert "terminal prompts disabled" in _said(refused)


def test_the_token_is_the_one_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub refuses a wrong one, for a public repository too; it is not in the log."""
    monkeypatch.setenv("WRONG_TOKEN", "ghp_not_a_token_of_anyone")
    refused = Run(tmp_path, _step(secret="WRONG_TOKEN"))
    assert refused.codes == [CheckoutRunCode.GIT] and "not_a_token" not in _said(refused), _said(refused)


def test_the_token_replaces_the_one_git_has(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """In a repository with a header for github.com (``actions/checkout`` leaves one): only ours (two: HTTP 400)."""
    git(tmp_path, "init", "--quiet", "project")
    git(tmp_path / "project", "config", "http.https://github.com/.extraheader", "AUTHORIZATION: basic b3RoZXI6b3RoZXI=")
    monkeypatch.chdir(tmp_path / "project")
    monkeypatch.setenv("WRONG_TOKEN", "ghp_not_a_token_of_anyone")
    refused = Run(tmp_path, _step(secret="WRONG_TOKEN"))
    assert "terminal prompts disabled" in _said(refused) and "400" not in _said(refused), _said(refused)


@pytest.mark.skipif(not os.environ.get(SECRET), reason=f"no {SECRET} in the environment")
def test_the_token_of_the_organisation(tmp_path: Path) -> None:
    accepted = Run(tmp_path, _step(secret=SECRET))
    assert accepted.result.ok and _head(tmp_path) == SECOND, _said(accepted)
    assert os.environ[SECRET] not in _said(accepted)
    assert os.environ[SECRET] not in (tmp_path / FOLDER / ".git" / "config").read_text(encoding="utf-8")


def test_ssh_without_a_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub is reached and refuses: the error says why."""
    known = (tmp_path / "known_hosts").as_posix()
    key = (tmp_path / "no-key").as_posix()
    options = ["IdentitiesOnly=yes", "IdentityAgent=none", f"IdentityFile={key}"]
    options += ["BatchMode=yes", "StrictHostKeyChecking=accept-new", f"UserKnownHostsFile={known}"]
    command = shlex.join(["ssh", "-F", "none", *(word for o in options for word in ("-o", o))])
    monkeypatch.setenv("GIT_SSH_COMMAND", command)
    refused = Run(tmp_path, _step(SSH))
    assert refused.codes == [CheckoutRunCode.GIT] and not (tmp_path / FOLDER).exists()
    assert "Permission denied (publickey)" in refused.result.errors[0].message
