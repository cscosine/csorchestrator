"""The local handler of ``Checkout``: the three modes (B12), the extras ``status``, ``diff`` and ``reset``
(``delete`` is the local backend's, for every kind).

A clone is complete or absent: made in a temporary sibling folder, then renamed into place. ``reset`` downloads only
what is missing: the ref checked out by force, then no local change, untracked or ignored file left; a folder that is
not a checkout of the recipe's repository is cloned anew. Every git command's output goes to the step's log; what
the checkout ends at (requested ref, commit, branch or tag, modified files) is its last lines.
"""

import os
import uuid
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import assert_never
from urllib.parse import urlsplit

from csorchestrator.backends.local import LocalCode, LocalContext
from csorchestrator.domain.checkout import (
    DIFF,
    RESET,
    STATUS,
    Checkout,
    CheckoutMode,
    Submodules,
    describe_submodules,
)
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.foundation.files import remove_tree, replace_folder
from csorchestrator.foundation.git import (
    Ambiguous,
    Git,
    GitFailed,
    HttpToken,
    RefKind,
    RemoteRef,
    RepoState,
    is_shallow,
    normalise_url,
)
from csorchestrator.foundation.process import Stopped

_SHOWN_CHANGES = 10


class CheckoutRunCode(StrEnum):
    REF_NOT_FOUND = "checkout.ref.not-found"
    REF_AMBIGUOUS = "checkout.ref.ambiguous"
    GIT = "checkout.git"
    NOT_A_CHECKOUT = "checkout.not-a-checkout"
    OTHER_REMOTE = "checkout.other-remote"
    DIRTY = "checkout.dirty"
    OTHER_BRANCH = "checkout.other-branch"
    LOCAL_COMMITS = "checkout.local-commits"
    NOT_FAST_FORWARD = "checkout.not-fast-forward"
    KEPT = "checkout.kept"
    MISSING = "checkout.missing"
    LOCAL_PATH = "checkout.local-path"


@dataclass(frozen=True)
class _Failed:
    """Why the checkout stopped: its diagnostics."""

    diagnostics: tuple[Diagnostic, ...]


class _Checkout:
    """One action of one checkout step."""

    def __init__(self, step: Checkout, context: LocalContext) -> None:
        self.step = step
        self.context = context
        self.path = step.local_path if step.local_path is not None else context.info.workspace / step.folder
        self.git = Git(context.info.token, on_line=context.output, auth=self._auth())

    def _auth(self) -> HttpToken | None:
        """The token for an HTTPS URL, from the environment variable named by ``secret``; SSH needs none."""
        url = urlsplit(self.step.url)
        if self.step.secret is None or url.scheme != "https" or not url.hostname:
            return None
        value = os.environ.get(self.step.secret)
        if not value:
            self.context.output(f"no {self.step.secret} in the environment: {self.step.url} without a token")
            return None
        return HttpToken(url.hostname, value)

    # --- diagnostics ---

    def _error(self, code: StrEnum, message: str, hint: str | None = None) -> _Failed:
        return _Failed((Diagnostic.error(code, message, step=self.step.key, hint=hint),))

    def _warning(self, code: StrEnum, message: str, hint: str | None = None) -> Diagnostic:
        return Diagnostic.warning(code, message, step=self.step.key, hint=hint)

    def _git_failed(self, error: GitFailed | Stopped) -> _Failed:
        if isinstance(error, Stopped):
            return self._error(LocalCode.PROCESS_INTERRUPTED, "git stopped on request")
        return self._error(CheckoutRunCode.GIT, error.describe())

    # --- the actions ---

    def run(self) -> Result[None]:
        action = self.context.action
        if action == STATUS:
            return self.status()
        if action == DIFF:
            return self.diff()
        mode = CheckoutMode.RESET if action == RESET else self.step.mode
        outcome = self.local(mode) if self.step.local_path is not None else self.checkout(mode)
        if isinstance(outcome, _Failed):
            return Result.failure(outcome.diagnostics)
        return Result.success(None, outcome)

    def checkout(self, mode: CheckoutMode) -> tuple[Diagnostic, ...] | _Failed:
        missing = not self.path.exists() or (self.path.is_dir() and not any(self.path.iterdir()))
        if missing:
            return self.clone()
        if mode is CheckoutMode.RESET:
            return self.reset()
        if not (self.path / ".git").exists():
            return self._error(
                CheckoutRunCode.NOT_A_CHECKOUT,
                f"{self.path} is there and is not a git checkout",
                hint="move it away, or use the reset extra to replace it",
            )
        state = self.git.status(self.path)
        if isinstance(state, GitFailed | Stopped):
            return self._git_failed(state)
        other_remote = self.other_remote()
        if isinstance(other_remote, _Failed):
            return other_remote
        if mode is CheckoutMode.KEEP:
            return self.keep(state, other_remote)
        if other_remote is not None:
            return _Failed((other_remote,))
        return self.update(state)

    def local(self, mode: CheckoutMode) -> tuple[Diagnostic, ...] | _Failed:
        """A checkout of the developer's: as it is; never cloned, never reset."""
        if mode is CheckoutMode.RESET:
            return self._error(
                CheckoutRunCode.LOCAL_PATH,
                f"{self.path} is your own checkout (local path): csorchestrator never resets it",
            )
        if not (self.path / ".git").exists():
            return self._error(
                CheckoutRunCode.LOCAL_PATH,
                f"{self.path} is not a git checkout (local path of {self.step.id!r})",
                hint="clone it there, or change the path in cs-workspace.local.toml",
            )
        self.context.output(f"your own checkout: {self.path}")
        return self.checkout(CheckoutMode.KEEP)

    def resolve(self) -> RemoteRef | _Failed:
        found = self.git.ls_remote(self.step.url, self.step.ref)
        match found:
            case RemoteRef():
                return found
            case Ambiguous():
                return self._error(
                    CheckoutRunCode.REF_AMBIGUOUS,
                    f"{self.step.ref!r} is both a branch and a tag of {self.step.url}",
                    hint=f"name one: refs/heads/{self.step.ref} or refs/tags/{self.step.ref}",
                )
            case None:
                return self._error(
                    CheckoutRunCode.REF_NOT_FOUND, f"no branch or tag {self.step.ref!r} in {self.step.url}"
                )
            case _:
                return self._git_failed(found)

    def clone(self) -> tuple[Diagnostic, ...] | _Failed:
        target = self.resolve()
        if isinstance(target, _Failed):
            return target
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.clone-{uuid.uuid4().hex[:8]}")
        try:
            made = self.fill(temporary, target)
            if isinstance(made, _Failed):
                return made
            replace_folder(temporary, self.path)
        finally:
            remove_tree(temporary)
        self.context.output(f"cloned into {self.path}")
        return self.report(target)

    def reset(self) -> tuple[Diagnostic, ...] | _Failed:
        """The files of a fresh clone at the ref, downloading only what is not there."""
        if not (self.path / ".git").exists():
            self.context.output(f"{self.path} is not a git checkout: cloned anew")
            return self.clone()
        url = self.git.remote_url(self.path)
        if isinstance(url, GitFailed | Stopped):
            return self._git_failed(url)
        if url is None or normalise_url(url) != normalise_url(self.step.url):
            self.context.output(f"{self.path} is a checkout of {url or 'no origin'}: cloned anew")
            return self.clone()
        target = self.resolve()
        if isinstance(target, _Failed):
            return target
        missing = self.missing(target)
        if isinstance(missing, _Failed):
            return missing
        if missing:
            fetched = self.git.fetch(self.path, _refspec(target), depth=self.step.depth)
            if fetched is not None:
                return self._git_failed(fetched)
        moved = self.check_out(self.path, target, force=True)
        if moved is not None:
            return moved
        done = self.git.reset_hard(self.path)
        if done is not None:
            return self._git_failed(done)
        modules = self.submodules(self.path, force=True)
        if modules is not None:
            return modules
        self.context.output(f"reset to {target.kind.value} {target.name} @ {_short_id(target.commit)}")
        return self.report(target)

    def missing(self, target: RemoteRef) -> bool | _Failed:
        """Whether ``target`` must be fetched: its commit is not here, a branch's remote ref is behind, or the full
        history is asked of a shallow repository."""
        if self.step.depth is None and is_shallow(self.path):
            return True
        names = [target.commit]
        if target.kind is RefKind.BRANCH:
            names.append(f"refs/remotes/origin/{target.name}")
        for name in names:
            found = self.git.rev_parse(self.path, name)
            if isinstance(found, GitFailed | Stopped):
                return self._git_failed(found)
            if found != target.commit:
                return True
        return False

    def fill(self, folder: Path, target: RemoteRef) -> None | _Failed:
        """A new repository in ``folder``: the remote, the ref fetched, checked out."""
        for done in (self.git.init(folder), self.git.remote_add(folder, self.step.url)):
            if done is not None:
                return self._git_failed(done)
        return self.fetch_and_checkout(folder, target) or self.submodules(folder)

    def fetch_and_checkout(self, folder: Path, target: RemoteRef) -> None | _Failed:
        fetched = self.git.fetch(folder, _refspec(target), depth=self.step.depth)
        if fetched is not None:
            return self._git_failed(fetched)
        return self.check_out(folder, target)

    def check_out(self, folder: Path, target: RemoteRef, *, force: bool = False) -> None | _Failed:
        """A branch: on it, at its commit, tracking its remote branch; a tag or a commit: detached at it. ``force``:
        local changes dropped."""
        if target.kind is RefKind.BRANCH:
            done = self.git.checkout(folder, target.commit, branch=target.name, force=force)
            done = done or self.git.set_upstream(folder, target.name, f"origin/{target.name}")
        else:
            done = self.git.checkout(folder, target.commit, force=force)
        return self._git_failed(done) if done is not None else None

    def submodules(self, folder: Path, *, force: bool = False) -> None | _Failed:
        """The step's submodules at the commits the checkout pins (none chosen: nothing done); ``force``: their local
        work dropped, as the checkout's (mode reset)."""
        match self.step.submodules:
            case Submodules.NONE:
                return None
            case Submodules.ALL:
                paths: tuple[str, ...] = ()
            case tuple():
                paths = tuple(str(p) for p in self.step.submodules)
            case _:  # pragma: no cover - mypy proves every choice is matched
                assert_never(self.step.submodules)
        done = self.git.submodules_update(folder, paths, depth=self.step.depth, force=force)
        if done is None and force:
            done = self.git.submodules_reset(folder)
        if done is not None:
            return self._git_failed(done)
        self.context.output(f"submodules {describe_submodules(self.step.submodules)}: at the commits the ref pins")
        return None

    def other_remote(self) -> Diagnostic | None | _Failed:
        """A warning when ``origin`` is not the recipe's repository."""
        url = self.git.remote_url(self.path)
        if isinstance(url, GitFailed | Stopped):
            return self._git_failed(url)
        if url is not None and normalise_url(url) == normalise_url(self.step.url):
            return None
        return Diagnostic.error(
            CheckoutRunCode.OTHER_REMOTE,
            f"{self.path} is a checkout of {url or 'no origin'}, not of {self.step.url}",
            step=self.step.key,
            hint="use the reset extra to replace it",
        )

    def keep(self, state: RepoState, other_remote: Diagnostic | None) -> tuple[Diagnostic, ...] | _Failed:
        """As it is, without the network: a warning when it is not what the recipe asks."""
        requested = self.git.rev_parse(self.path, self.step.ref.removeprefix("refs/heads/").removeprefix("refs/tags/"))
        if isinstance(requested, GitFailed | Stopped):
            return self._git_failed(requested)
        on_ref = state.branch == _short(self.step.ref) or (state.branch is None and requested == state.commit)
        self._describe(state)
        problems = []
        if other_remote is not None:
            problems.append(self._warning(other_remote.code, other_remote.message, other_remote.hint))
        if not on_ref or state.dirty:
            what = "on the ref" if on_ref else f"the recipe asks for {self.step.ref}"
            problems.append(
                self._warning(
                    CheckoutRunCode.KEPT,
                    f"kept as it is: {_where(state)}, {_count(state.changes)} ({what})",
                    hint="mode keep: the checkout is not changed; update or reset to follow the recipe",
                )
            )
        return tuple(problems)

    def update(self, state: RepoState) -> tuple[Diagnostic, ...] | _Failed:
        """Fetch and fast-forward; anything that could lose or hide local work fails."""
        if state.dirty:
            return self._error(
                CheckoutRunCode.DIRTY,
                f"{self.path} has {_count(state.changes)}: {_list(state.changes)}",
                hint="commit or stash them; or mode keep to build it as it is, reset to drop them",
            )
        target = self.resolve()
        if isinstance(target, _Failed):
            return target
        fetched = self.git.fetch(self.path, _refspec(target), depth=self.step.depth)
        if fetched is not None:
            return self._git_failed(fetched)
        if target.kind is RefKind.BRANCH:
            if state.branch != target.name:
                return self._other_branch(state, f"branch {target.name}")
            if state.upstream is not None and state.ahead > 0:
                return self._error(
                    CheckoutRunCode.LOCAL_COMMITS,
                    f"{target.name} has {state.ahead} local commit(s) not on {self.step.url}",
                    hint="push them, or mode keep to build them",
                )
            if state.commit != target.commit and self.step.depth is None:  # shallow: no history to compare
                forward = self.git.is_ancestor(self.path, state.commit or "HEAD", target.commit)
                if isinstance(forward, GitFailed | Stopped):
                    return self._git_failed(forward)
                if not forward:
                    return self._error(
                        CheckoutRunCode.NOT_FAST_FORWARD,
                        f"{target.name} at {_short_id(state.commit)} cannot fast-forward to {_short_id(target.commit)}",
                        hint="the history differs from the remote's: reset to follow it, keep to build it",
                    )
        else:
            if state.branch is not None:
                return self._other_branch(state, f"{target.kind.value} {target.name}")
            if state.commit is not None and state.commit != target.commit:
                holders = self.git.refs_containing(self.path, state.commit)
                if isinstance(holders, GitFailed | Stopped):
                    return self._git_failed(holders)
                if not holders:
                    return self._error(
                        CheckoutRunCode.LOCAL_COMMITS,
                        f"detached at {_short_id(state.commit)}, a commit no branch or tag of the remote holds",
                        hint="put it on a branch and push it; or mode keep to build it",
                    )
        if state.commit == target.commit:
            self.context.output("up to date")
        else:
            moved = self.check_out(self.path, target)
            if moved is not None:
                return moved
            self.context.output(f"moved from {_short_id(state.commit)} to {_short_id(target.commit)}")
        modules = self.submodules(self.path)
        if modules is not None:
            return modules
        return self.report(target)

    def _other_branch(self, state: RepoState, wanted: str) -> _Failed:
        return self._error(
            CheckoutRunCode.OTHER_BRANCH,
            f"{self.path} is {_where(state)}, the recipe asks for {wanted}",
            hint="switch it back; or mode keep to build it as it is, reset to follow the recipe",
        )

    def report(self, target: RemoteRef) -> tuple[Diagnostic, ...] | _Failed:
        state = self.git.status(self.path)
        if isinstance(state, GitFailed | Stopped):
            return self._git_failed(state)
        self.context.output(
            f"requested {self.step.ref}: {target.kind.value} {target.name} @ {_short_id(target.commit)}"
        )
        self._describe(state)
        return ()

    def _describe(self, state: RepoState) -> None:
        self.context.output(f"{self.path}: {_where(state)}, {_count(state.changes)}")
        for change in state.changes[:_SHOWN_CHANGES]:
            self.context.output(f"  {change}")

    def status(self) -> Result[None]:
        if not (self.path / ".git").exists():
            return Result.success(None, [self._warning(CheckoutRunCode.MISSING, f"{self.path} is not checked out")])
        state = self.git.status(self.path)
        if isinstance(state, GitFailed | Stopped):
            return Result.failure(self._git_failed(state).diagnostics)
        url = self.git.remote_url(self.path)
        if isinstance(url, GitFailed | Stopped):
            return Result.failure(self._git_failed(url).diagnostics)
        self.context.output(f"origin: {url or 'none'}")
        if state.upstream is not None:
            self.context.output(f"upstream {state.upstream}: {state.ahead} ahead, {state.behind} behind")
        self._describe(state)
        return Result.success(None)

    def diff(self) -> Result[None]:
        if not (self.path / ".git").exists():
            return Result.success(None, [self._warning(CheckoutRunCode.MISSING, f"{self.path} is not checked out")])
        for args in (["status", "--short"], ["diff", "--stat"], ["diff"]):
            done = self.git.run(args, self.path)
            if isinstance(done, GitFailed | Stopped):
                return Result.failure(self._git_failed(done).diagnostics)
        self.context.output(f"in your diff tool: git -C {self.path} difftool")
        return Result.success(None)


def run_checkout(step: Checkout, context: LocalContext) -> Result[None]:
    return _Checkout(step, context).run()


def _refspec(target: RemoteRef) -> str:
    match target.kind:
        case RefKind.BRANCH:
            return f"+refs/heads/{target.name}:refs/remotes/origin/{target.name}"
        case RefKind.TAG:
            return f"+refs/tags/{target.name}:refs/tags/{target.name}"
        case RefKind.COMMIT:
            return target.commit
        case _:  # pragma: no cover - mypy proves every kind is matched
            assert_never(target.kind)


def _short(ref: str) -> str:
    return ref.removeprefix("refs/heads/")


def _short_id(commit: str | None) -> str:
    return commit[:12] if commit else "no commit"


def _where(state: RepoState) -> str:
    on = f"branch {state.branch}" if state.branch is not None else "detached"
    return f"{on} @ {_short_id(state.commit)}"


def _count(changes: tuple[str, ...]) -> str:
    return "no modified files" if not changes else f"{len(changes)} modified file{'s' if len(changes) > 1 else ''}"


def _list(changes: tuple[str, ...]) -> str:
    shown = ", ".join(changes[:_SHOWN_CHANGES])
    return shown + (f" and {len(changes) - _SHOWN_CHANGES} more" if len(changes) > _SHOWN_CHANGES else "")
