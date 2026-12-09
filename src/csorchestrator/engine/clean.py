"""Cleaning an area of the workspace (B7): ``src`` (the checkouts), ``build``, ``install``, ``deploy`` (csCMake's
folders), ``all`` (everything written).

First a plan, shown before anything is deleted: each place with its size, and the git checkouts kept because they
hold work found nowhere else (modified or untracked files, commits on no remote branch or tag), unless the developer
names them. Then each place is moved aside (instant: the workspace can be used again at once; a place in use is left
whole and reported), then deleted (``apply_clean``; or ``move_aside_plan`` now and ``delete_aside`` later, on
another thread). The run history (``.csorchestrator``) stays unless asked; a workspace that is a link stays a link,
only what is in it goes. Checkouts are looked for in ``src`` and ``all`` only: a git folder in a build (a CMake
download) is output like the rest.

``libs`` (the providers' releases) comes with S3.
"""

import os
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import Path

from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.result import Result
from csorchestrator.domain.workspace import STATE_FOLDER
from csorchestrator.domain.workspace import Area as WorkspaceArea
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.files import delete_path, describe_size, move_aside, size_of
from csorchestrator.foundation.git import Git, GitFailed
from csorchestrator.foundation.process import Stopped

STATE = Path(STATE_FOLDER)
"""csorchestrator's own folder in the workspace: the run history, the bug reports."""


class Area(Enum):
    SRC = WorkspaceArea.SRC.value
    BUILD = WorkspaceArea.BUILD.value
    INSTALL = WorkspaceArea.INSTALL.value
    DEPLOY = WorkspaceArea.DEPLOY.value
    ALL = "all"

    def describe(self) -> str:
        return _DESCRIBED[self]

    @property
    def has_checkouts(self) -> bool:
        """Checkouts are looked for (and kept, with their work) in this area."""
        return self in (Area.SRC, Area.ALL)


_DESCRIBED = {
    Area.SRC: "the checkouts (src)",
    Area.BUILD: "the build folders (build)",
    Area.INSTALL: "the installed files (install)",
    Area.DEPLOY: "the deployments (deploy)",
    Area.ALL: "the whole workspace",
}


class CleanCode(StrEnum):
    KEPT = "clean.kept"
    UNKNOWN_DISCARD = "clean.discard.unknown"
    FAILED = "clean.failed"


@dataclass(frozen=True)
class Doomed:
    """A place to delete, relative to the workspace."""

    path: Path
    size: int


@dataclass(frozen=True)
class Kept:
    """A git checkout left in place: its work is found nowhere else. The lists, for the developer to decide (each
    at most ``LISTED`` long; ``commits`` may be more)."""

    path: Path
    why: str
    modified: tuple[str, ...] = ()
    untracked: tuple[str, ...] = ()
    commits: tuple[str, ...] = ()
    """Commits on no branch or tag of its remote (``1a2b3c4 subject``), the newest first."""


LISTED = 1000
"""The most commits looked for in a kept checkout: a list to read, not a history."""


@dataclass(frozen=True)
class CleanPlan:
    workspace: Path
    area: Area
    doomed: tuple[Doomed, ...]
    kept: tuple[Kept, ...]

    @property
    def size(self) -> int:
        return sum(d.size for d in self.doomed)

    def lines(self) -> list[str]:
        """What the plan deletes and keeps, for the question before it."""
        if not self.doomed:
            lines = [f"nothing to delete in {self.area.describe()} of {self.workspace}"]
        else:
            lines = [f"delete {self.area.describe()} of {self.workspace}, {describe_size(self.size)}:"]
            lines += [f"  {d.path.as_posix()}  {describe_size(d.size)}" for d in self.doomed]
        if self.kept:
            lines.append("kept, with work found nowhere else (name them with discard to delete them too):")
            lines += [f"  {k.path.as_posix()}: {k.why}" for k in self.kept]
        return lines


def plan_clean(
    workspace: Path,
    area: Area,
    *,
    history: bool = False,
    discard: Collection[Path] = (),
    busy: Collection[Path] = (),
    token: CancellationToken | None = None,
) -> Result[CleanPlan]:
    """What cleaning ``area`` deletes. ``history``: the run history too (``all`` only). ``discard``: kept checkouts
    (relative to the workspace) deleted anyway. ``busy``: places being deleted already (absolute), left out."""
    root = workspace if area is Area.ALL else workspace / area.value
    discarded = {Path(p) for p in discard}
    skip = {workspace / STATE} if area is Area.ALL and not history else set()
    skip |= {Path(p) for p in busy}
    repositories = _repositories(root, skip) if area.has_checkouts else []
    unknown = sorted(discarded - {repo.relative_to(workspace) for repo in repositories})
    if unknown:
        return Result.failure(
            Diagnostic.error(
                CleanCode.UNKNOWN_DISCARD,
                f"discard {p.as_posix()}: not a git checkout in {area.describe()}",
                hint="the kept checkouts are listed by the plan",
            )
            for p in unknown
        )
    git = Git(token or CancellationToken())
    protected: dict[Path, Kept] = {}
    for repo in repositories:
        work = None if repo.relative_to(workspace) in discarded else _local_work(git, repo, workspace)
        if work is not None:
            protected[repo] = work
    doomed = [Doomed(p.relative_to(workspace), size_of(p)) for p in _places(root, skip, set(protected))]
    kept = [work for _, work in sorted(protected.items())]
    return Result.success(CleanPlan(workspace, area, tuple(doomed), tuple(kept)))


def apply_clean(plan: CleanPlan) -> Result[int]:
    """Delete what ``plan`` lists: each place moved aside, then deleted. The number of places deleted; a place that
    cannot be moved or deleted is an error, the others are deleted all the same."""
    moved = move_aside_plan(plan)
    deleted = delete_aside(plan.workspace, moved.asides)
    problems = [*deleted.diagnostics, *moved.problems]
    if deleted.value is None or moved.failed:
        return Result.failure(problems)
    return Result.success(deleted.value, problems)


@dataclass(frozen=True)
class Moved:
    """The places moved aside, to delete; the problems: a place not moved (an error), a checkout kept (a warning)."""

    asides: tuple[Path, ...]
    problems: tuple[Diagnostic, ...]

    @property
    def failed(self) -> bool:
        return any(d.level is Level.ERROR for d in self.problems)


def move_aside_plan(plan: CleanPlan) -> Moved:
    """Each place of ``plan`` moved aside (instant: its place is free at once). A place that cannot be moved is an
    error, the others are moved all the same."""
    errors: list[Diagnostic] = []
    asides: list[Path] = []
    for doomed in plan.doomed:
        path = plan.workspace / doomed.path
        try:
            aside = move_aside(path)
        except FileNotFoundError:
            continue  # gone since the plan
        except OSError as e:
            errors.append(
                Diagnostic.error(
                    CleanCode.FAILED,
                    f"cannot delete {path}: {e}",
                    hint="a file in it may be in use: close what uses it, then clean again",
                )
            )
            continue
        asides.append(aside)
    warnings = [
        Diagnostic.warning(CleanCode.KEPT, f"kept {(plan.workspace / k.path).as_posix()}: {k.why}") for k in plan.kept
    ]
    return Moved(tuple(asides), (*errors, *warnings))


def delete_aside(workspace: Path, asides: Collection[Path]) -> Result[int]:
    """Delete the places moved aside; how many. One that cannot be deleted is an error (it stays hidden in its
    folder: the next clean of that area deletes it), the others are deleted all the same."""
    errors: list[Diagnostic] = []
    deleted = 0
    for aside in asides:
        try:
            delete_path(aside)
        except OSError as e:
            where = aside.relative_to(workspace).as_posix() if aside.is_relative_to(workspace) else str(aside)
            errors.append(
                Diagnostic.error(
                    CleanCode.FAILED, f"{where} (moved aside) not deleted: {e}", hint="clean the area again"
                )
            )
            continue
        deleted += 1
    return Result.failure(errors) if errors else Result.success(deleted)


def _repositories(root: Path, skip: set[Path]) -> list[Path]:
    """The git checkouts under ``root``, not looking inside one (nor into a link)."""
    if not root.is_dir():
        return []
    found = []
    for folder, folders, _ in os.walk(root):
        here = Path(folder)
        if (here / ".git").exists() and here != root:
            found.append(here)
            folders.clear()
            continue
        folders[:] = sorted(f for f in folders if here / f not in skip and f != ".git")
    return found


def _local_work(git: Git, repo: Path, workspace: Path) -> Kept | None:
    """The work ``repo`` holds that is found nowhere else, or ``None``."""
    path = repo.relative_to(workspace)
    state = git.status(repo)
    if isinstance(state, GitFailed | Stopped):
        return Kept(path, "git cannot read it" + (f" ({state.describe()})" if isinstance(state, GitFailed) else ""))
    commits: tuple[str, ...] = ()
    if state.commit is not None:
        found = git.local_commits(repo, state.commit, LISTED)
        if isinstance(found, GitFailed | Stopped):
            return Kept(path, "git cannot read it")
        commits = tuple(c for c in found if c)
    if not state.dirty and not commits:
        return None
    untracked = set(state.untracked)
    modified = tuple(c for c in state.changes if c not in untracked)
    if state.dirty:
        count = len(state.changes)
        why = f"{count} modified or untracked file{'s' if count > 1 else ''}"
    else:
        assert state.commit is not None
        why = f"commit {state.commit[:12]} is on no branch or tag of its remote"
    return Kept(path, why, modified, state.untracked, commits)


def _places(folder: Path, skip: set[Path], protected: set[Path]) -> Sequence[Path]:
    """The children of ``folder`` to delete whole; into those holding a protected checkout, the places around it."""
    if not folder.is_dir():
        return []
    places: list[Path] = []
    for child in sorted(folder.iterdir()):
        if child in skip or child in protected:
            continue
        if not child.is_symlink() and any(child in p.parents for p in protected):
            places += _places(child, skip, protected)
        else:
            places.append(child)
    return places
