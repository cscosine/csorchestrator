"""Local git repositories for the tests and the smoke project: a bare ``origin`` laid out like
csOrchestratorTestRepo, built with fixed authors and dates (the same commits every time), no network; and the local
cases of a checkout (dirty, on a feature branch).

The smoke project runs it as a script (a recipe loaded by path cannot import ``tests``)::

    python remotes.py origin <folder>              # <folder>/origin.git, unless it is there
    python remotes.py cases <origin> <folder>      # <folder>/<case> for each case, made again
    python remotes.py projects <sources> <folder>  # <folder>/<project>.git for each folder of <sources>
"""

import os
import shutil
import subprocess
import sys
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


CASES = ("dirty-keep", "dirty-update", "feature-keep", "feature-update")
"""Clones of ``origin`` at ``main``: ``dirty-*`` with STATUS.txt modified, ``feature-*`` on a branch ``feature/x``
with one commit of its own."""


def make_cases(origin: Path, folder: Path) -> None:
    for case in CASES:
        clone = folder / case
        if clone.exists():
            shutil.rmtree(clone)
        folder.mkdir(parents=True, exist_ok=True)
        git(folder, "clone", "--quiet", "--branch", "main", str(origin), case)
        if case.startswith("dirty"):
            (clone / "STATUS.txt").write_text("edited here", encoding="utf-8")
        else:
            git(clone, "checkout", "--quiet", "-b", "feature/x")
            commit_file(clone, "FEATURE.txt", "x", "feature x")
        print(f"{clone}: {case}")


def publish_project(source: Path, folder: Path) -> str:
    """``<folder>/<name>.git`` (bare, ``main``) holding the files of ``source``: made at the first call, then a
    commit on top when they changed (a checkout of it updates). ``<folder>/<name>-work`` is the clone it is pushed
    from."""
    name = source.name
    origin, work = folder / f"{name}.git", folder / f"{name}-work"
    if not origin.exists():
        origin.mkdir(parents=True)
        git(origin, "init", "--quiet", "--bare", "--initial-branch=main")
        if work.exists():
            shutil.rmtree(work)
        work.mkdir()
        git(work, "init", "--quiet", "--initial-branch=main")
        git(work, "remote", "add", "origin", str(origin))
    for old in work.iterdir():
        if old.name != ".git":
            shutil.rmtree(old) if old.is_dir() else old.unlink()
    shutil.copytree(source, work, dirs_exist_ok=True)
    git(work, "add", "--all")
    if not git(work, "status", "--porcelain"):
        return f"{origin}: up to date"
    git(work, "commit", "--quiet", "-m", f"{name}: the files of {source}")
    git(work, "push", "--quiet", "origin", "main")
    return f"{origin}: published"


def main(args: list[str]) -> int:
    match args:
        case ["origin", folder]:
            if (Path(folder) / "origin.git").exists():
                print(f"{Path(folder) / 'origin.git'} is there")
            else:
                print(f"made {make_test_repo(Path(folder)).origin}")
            return 0
        case ["cases", origin, folder]:
            make_cases(Path(origin), Path(folder))
            return 0
        case ["projects", sources, folder]:
            for source in sorted(p for p in Path(sources).iterdir() if p.is_dir()):
                print(publish_project(source, Path(folder)))
            return 0
        case _:
            print(__doc__, file=sys.stderr)
            return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
