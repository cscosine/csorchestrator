"""Local git repositories for the tests: a bare ``origin`` laid out like csOrchestratorTestRepo, built with fixed
authors and dates (the same commits every time), no network."""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

_ENV = {
    "GIT_AUTHOR_NAME": "tester",
    "GIT_AUTHOR_EMAIL": "tester@example.invalid",
    "GIT_COMMITTER_NAME": "tester",
    "GIT_COMMITTER_EMAIL": "tester@example.invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def git(folder: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=folder, env=os.environ | _ENV, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def commit_file(folder: Path, name: str, text: str, message: str) -> str:
    (folder / name).write_text(text, encoding="utf-8")
    git(folder, "add", name)
    git(folder, "commit", "--quiet", "-m", message)
    return git(folder, "rev-parse", "HEAD")


@dataclass(frozen=True)
class TestRepo:
    """``origin`` (bare): ``main`` (STATUS.txt "initial", then "tag" at the annotated tag ``v0.0.1``), ``dev``
    (STATUS.txt "dev", from "initial"), the lightweight tag ``light`` on "initial", and ``both`` a branch and a tag.
    ``work``: a clone to push more commits from."""

    __test__ = False  # not a test class

    origin: Path
    work: Path
    initial: str
    tagged: str
    dev: str

    @property
    def url(self) -> str:
        return str(self.origin)

    def push_main(self, text: str) -> str:
        """One more commit on ``main`` of the origin."""
        git(self.work, "checkout", "--quiet", "main")
        commit = commit_file(self.work, "STATUS.txt", text, text)
        git(self.work, "push", "--quiet", "origin", "main")
        return commit


def make_test_repo(root: Path) -> TestRepo:
    origin, work = root / "origin.git", root / "work"
    origin.mkdir(parents=True)
    git(origin, "init", "--quiet", "--bare", "--initial-branch=main")
    work.mkdir()
    git(work, "init", "--quiet", "--initial-branch=main")
    git(work, "remote", "add", "origin", str(origin))
    initial = commit_file(work, "STATUS.txt", "initial", "initial")
    git(work, "tag", "light")
    git(work, "checkout", "--quiet", "-b", "dev")
    dev = commit_file(work, "STATUS.txt", "dev", "dev")
    git(work, "checkout", "--quiet", "main")
    tagged = commit_file(work, "STATUS.txt", "tag", "tag")
    git(work, "tag", "-a", "v0.0.1", "-m", "v0.0.1")
    git(work, "branch", "both")
    git(work, "tag", "both")
    git(work, "push", "--quiet", "origin", "main", "dev", "refs/heads/both", "--tags")
    return TestRepo(origin, work, initial, tagged, dev)
