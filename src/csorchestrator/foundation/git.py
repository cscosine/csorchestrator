"""Plain ``git`` through ``foundation.process``: cancellable, no stdin, its own process group, git's own messages.

Every command runs with ``GIT_TERMINAL_PROMPT=0`` (a missing credential fails instead of waiting for a password) and
the C locale (stable output to parse). The outcomes are typed values, never exceptions: a command that fails is a
``GitFailed`` (its command and output), a stop is ``Stopped``; the layers above turn them into diagnostics.

A token for HTTPS (``HttpToken``) is given to git through ``GIT_CONFIG_*`` environment variables, as an
``http.<host>.extraheader``: never in the arguments, the URL or ``.git/config``, so never in a log or on disk.
"""

import base64
import os
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.process import Exited, OnLine, Stopped, run_process
from csorchestrator.foundation.stream import Stream

_SHA = re.compile(r"^[0-9a-f]{40}$")
_ERRORS = ("fatal:", "error:")
_TRANSPORT = "fatal: Could not read from remote repository"
_SCP = re.compile(r"^(?:[^@/]+@)?([^:/]+):(?!//)(.+)$")  # git@github.com:owner/repo.git


@dataclass(frozen=True)
class GitFailed:
    """A git command that failed: its arguments (``git`` first) and what it printed. ``code`` is ``None`` when git
    could not be started at all (not installed)."""

    command: tuple[str, ...]
    code: int | None
    output: tuple[str, ...]

    def describe(self) -> str:
        what = " ".join(self.command[1:3])
        if self.code is None:
            return f"git {what}: git could not be started ({self.output[-1] if self.output else 'not found'})"
        return f"git {what} failed (exit code {self.code}): {self._reason()}"

    def _reason(self) -> str:
        """The line of the output that says why: git's own error, not the advice after it; when a transport failed, what
        the transport said (ssh: ``Permission denied (publickey)``), before it."""
        lines = [line.strip() for line in self.output if line.strip()]
        errors = [i for i, line in enumerate(lines) if line.startswith(_ERRORS)]
        if not errors:
            return lines[-1] if lines else "no output"
        at = errors[-1]
        return lines[at - 1] if at > 0 and lines[at].startswith(_TRANSPORT) else lines[at]


GitError = GitFailed | Stopped
"""Why a git operation gave no value: it failed, or it was stopped."""


class RefKind(Enum):
    BRANCH = "branch"
    TAG = "tag"
    COMMIT = "commit"


@dataclass(frozen=True)
class RemoteRef:
    """A ref resolved on the remote: what it is, and the commit it names (a tag peeled to its commit)."""

    name: str
    kind: RefKind
    commit: str


@dataclass(frozen=True)
class Ambiguous:
    """The name is both a branch and a tag of the remote: the recipe must say which (``refs/heads/…`` or
    ``refs/tags/…``)."""

    name: str


@dataclass(frozen=True)
class RepoState:
    """A checkout as it is: from ``git status`` only (local, instant)."""

    commit: str | None  # none: no commit yet
    branch: str | None  # none: detached
    upstream: str | None
    ahead: int
    behind: int
    changes: tuple[str, ...]  # modified, added, deleted, untracked: their paths
    untracked: tuple[str, ...] = ()  # those of ``changes`` git does not track (a new folder: the folder)

    @property
    def dirty(self) -> bool:
        return bool(self.changes)


@dataclass(frozen=True)
class HttpToken:
    """A token for HTTPS remotes of ``host`` (e.g. a GitHub token for github.com), sent as an HTTP header. It is the
    only one: a header git has already for ``host`` (``actions/checkout`` leaves one in the repository it checks out) is
    cleared first, GitHub refuses two (HTTP 400)."""

    host: str
    value: str

    def environment(self) -> dict[str, str]:
        basic = base64.b64encode(f"x-access-token:{self.value}".encode()).decode()
        key = f"http.https://{self.host}/.extraheader"
        return {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": key,
            "GIT_CONFIG_VALUE_0": "",  # an empty value clears the ones before it
            "GIT_CONFIG_KEY_1": key,
            "GIT_CONFIG_VALUE_1": f"AUTHORIZATION: basic {basic}",
        }


@dataclass(frozen=True)
class RepoUrl:
    """A repository's address made comparable: SSH, ``ssh://`` and HTTPS of one repository are equal (host and
    path, no ``.git``, no user or token, case-insensitive host); a local path or ``file://`` is its resolved path."""

    host: str  # empty for a local repository
    path: str

    def describe(self) -> str:
        return f"{self.host}/{self.path}" if self.host else self.path


def normalise_url(url: str) -> RepoUrl:
    text = url.strip()
    if "://" in text:
        parts = urlsplit(text)
        if parts.scheme == "file":  # file:///C:/x (as_uri), file://localhost/x; file://C:\x puts the drive in netloc
            local = url2pathname(parts.path) if parts.netloc in ("", "localhost") else parts.netloc + parts.path
            return RepoUrl("", str(Path(local).resolve()))
        host, path = (parts.hostname or "").lower(), parts.path
    elif (scp := _SCP.match(text)) and not Path(text).exists():
        host, path = scp.group(1).lower(), scp.group(2)
    else:
        return RepoUrl("", str(Path(text).resolve()))
    path = path.strip("/")
    path = path.removesuffix(".git").rstrip("/")
    return RepoUrl(host, path)


def web_url(url: str) -> str:
    """The address over the web of what ``url`` names: an SSH one as HTTPS, the others as they are (no token)."""
    if "://" in url and urlsplit(url).scheme != "ssh":
        return url.rstrip("/")
    found = normalise_url(url)
    return f"https://{found.host}/{found.path}" if found.host else Path(found.path).as_uri()


def public_url(url: str) -> str | None:
    """The address over the web to write for others: HTTPS, no user, no token; ``None``: a repository of this
    machine."""
    found = normalise_url(url)
    return f"https://{found.host}/{found.path}" if found.host else None


def is_commit_id(ref: str) -> bool:
    """A full commit id (40 hex digits): resolved without asking the remote."""
    return bool(_SHA.match(ref))


class Git:
    """Runs git for one operation: its stop (``token``), where its output goes as it comes (``on_line``, e.g. the
    step's log; ``None``: kept only), and its credential (``auth``)."""

    def __init__(
        self, token: CancellationToken, *, on_line: OnLine | None = None, auth: HttpToken | None = None
    ) -> None:
        self.token = token
        self.on_line = on_line
        self.auth = auth

    def _environment(self) -> dict[str, str]:
        env = dict(os.environ)
        env |= {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "LANGUAGE": "C"}
        if self.auth is not None:  # replaces any GIT_CONFIG_COUNT of the user's environment, for this command only
            env |= self.auth.environment()
        return env

    def run(self, args: Sequence[str], cwd: Path | None = None, *, show: bool = True) -> tuple[str, ...] | GitError:
        """``git <args>``: its output lines when it succeeds. ``show``: also to ``on_line`` as they come."""
        command = ("git", *args)
        lines: list[str] = []
        lock = threading.Lock()

        def on_line(line: str, stream: Stream) -> None:
            with lock:
                lines.append(line)
            if show and self.on_line is not None:
                self.on_line(line, stream)

        try:
            outcome = run_process(command, on_line, self.token, cwd=cwd, env=self._environment())
        except OSError as e:
            return GitFailed(command, None, (str(e),))
        match outcome:
            case Exited(code=0):
                return tuple(lines)
            case Exited(code=code):
                return GitFailed(command, code, tuple(lines))
            case Stopped():
                return outcome
        raise AssertionError(outcome)  # pragma: no cover - mypy proves every outcome is matched

    def _query(self, args: Sequence[str], cwd: Path | None = None) -> tuple[str, ...] | GitError:
        return self.run(args, cwd, show=False)

    # --- the remote ---

    def ls_remote(self, url: str, ref: str) -> RemoteRef | Ambiguous | None | GitError:
        """What ``ref`` names on the remote (one round trip, no clone); ``None`` when it does not exist. A full
        commit id is returned as it is (a remote does not list commits)."""
        if is_commit_id(ref):
            return RemoteRef(ref, RefKind.COMMIT, ref)
        listed = self._query(["ls-remote", url, ref, f"{ref}^{{}}"])  # the second: an annotated tag, peeled
        if isinstance(listed, GitFailed | Stopped):
            return listed
        refs: dict[str, str] = {}
        for line in listed:
            commit, _, name = line.partition("\t")
            refs[name] = commit
        candidates = (
            [ref] if ref.startswith("refs/") else [f"refs/heads/{ref}", f"refs/tags/{ref}"]
        )  # ls-remote matches by suffix: keep the exact names only
        found = [name for name in candidates if name in refs]
        if len(found) > 1:
            return Ambiguous(ref)
        if not found:
            return None
        name = found[0]
        if name.startswith("refs/tags/"):
            commit = refs.get(name + "^{}", refs[name])  # an annotated tag: the commit it points to
            return RemoteRef(name.removeprefix("refs/tags/"), RefKind.TAG, commit)
        return RemoteRef(name.removeprefix("refs/heads/"), RefKind.BRANCH, refs[name])

    def ls_remote_tags(self, url: str, pattern: str) -> dict[str, str] | GitError:
        """The tags of the remote matching ``pattern`` (``v1.2.0-rc*``), each with the commit it names (an annotated
        one peeled)."""
        listed = self._query(["ls-remote", url, f"refs/tags/{pattern}"])  # * matches the peeled ones too
        if isinstance(listed, GitFailed | Stopped):
            return listed
        refs = {name: commit for commit, _, name in (line.partition("\t") for line in listed)}
        return {
            name.removeprefix("refs/tags/"): refs.get(name + "^{}", commit)
            for name, commit in refs.items()
            if not name.endswith("^{}")
        }

    # --- a local repository ---

    def init(self, folder: Path) -> None | GitError:
        done = self.run(["init", "--quiet", str(folder)])
        return done if isinstance(done, GitFailed | Stopped) else None

    def remote_add(self, folder: Path, url: str, name: str = "origin") -> None | GitError:
        done = self._query(["remote", "add", name, url], folder)
        return done if isinstance(done, GitFailed | Stopped) else None

    def remote_url(self, folder: Path, name: str = "origin") -> str | None | GitError:
        """The URL of the remote ``name``; ``None`` when there is no such remote."""
        listed = self._query(["remote"], folder)
        if isinstance(listed, GitFailed | Stopped):
            return listed
        if name not in listed:
            return None
        url = self._query(["remote", "get-url", name], folder)
        return url if isinstance(url, GitFailed | Stopped) else url[0]

    def fetch(self, folder: Path, refspec: str, *, depth: int | None = None, remote: str = "origin") -> None | GitError:
        """Fetch ``refspec`` from ``remote`` (its progress shown); ``depth``: a shallow fetch; without it, a shallow
        repository gets its full history."""
        args = ["fetch", "--no-tags", "--progress", remote, refspec]
        if depth is not None:
            args[1:1] = [f"--depth={depth}"]
        elif is_shallow(folder):
            args[1:1] = ["--unshallow"]
        done = self.run(args, folder)
        return done if isinstance(done, GitFailed | Stopped) else None

    def checkout(self, folder: Path, target: str, *, branch: str | None = None, force: bool = False) -> None | GitError:
        """Check ``target`` out: on ``branch`` (created or reset to it), else detached; ``force``: local changes
        dropped."""
        args = ["checkout", "--quiet", *(["--force"] if force else [])]
        args += ["-B", branch, target] if branch is not None else ["--detach", target]
        done = self.run(args, folder)
        return done if isinstance(done, GitFailed | Stopped) else None

    def reset_hard(self, folder: Path) -> None | GitError:
        """The index and the files as the commit checked out; then no untracked or ignored file left."""
        for args in (["reset", "--hard", "--quiet"], ["clean", "-xdff", "--quiet"]):
            done = self.run(args, folder)
            if isinstance(done, GitFailed | Stopped):
                return done
        return None

    def submodules_update(
        self, folder: Path, paths: Sequence[str], *, depth: int | None = None, force: bool = False
    ) -> None | GitError:
        """The submodules at ``paths`` (none named: all of them), each with its own, at the commits the checkout pins:
        their URLs synced from ``.gitmodules``, cloned or fetched (``depth``: shallow), checked out (``force``: local
        changes dropped). The credential of the checkout goes to them too (same host)."""
        pathspec = ["--", *paths] if paths else []
        update = ["submodule", "update", "--init", "--recursive", "--progress"]
        update += [*(["--force"] if force else []), *([f"--depth={depth}"] if depth is not None else []), *pathspec]
        for args in (["submodule", "sync", "--recursive", "--quiet", *pathspec], update):
            done = self.run(args, folder)
            if isinstance(done, GitFailed | Stopped):
                return done
        return None

    def submodules_reset(self, folder: Path) -> None | GitError:
        """In every submodule checked out (recursively): the files as its commit, no untracked or ignored file."""
        command = "git reset --hard --quiet && git clean -xdff --quiet"
        done = self.run(["submodule", "foreach", "--recursive", "--quiet", command], folder)
        return done if isinstance(done, GitFailed | Stopped) else None

    def set_upstream(self, folder: Path, branch: str, upstream: str) -> None | GitError:
        done = self._query(["branch", "--quiet", f"--set-upstream-to={upstream}", branch], folder)
        return done if isinstance(done, GitFailed | Stopped) else None

    def rev_parse(self, folder: Path, rev: str) -> str | None | GitError:
        """The commit ``rev`` names; ``None`` when it names none."""
        done = self.run(["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], folder, show=False)
        if isinstance(done, GitFailed) and done.code == 1:
            return None
        return done if isinstance(done, GitFailed | Stopped) else done[0]

    def tags_at(self, folder: Path, commit: str) -> tuple[str, ...] | GitError:
        return self._query(["tag", "--points-at", commit], folder)

    def is_ancestor(self, folder: Path, ancestor: str, descendant: str) -> bool | GitError:
        """Whether ``ancestor`` is in the history of ``descendant`` (a fast-forward from one to the other)."""
        done = self.run(["merge-base", "--is-ancestor", ancestor, descendant], folder, show=False)
        if isinstance(done, GitFailed) and done.code == 1:
            return False
        return done if isinstance(done, GitFailed | Stopped) else True

    def refs_containing(self, folder: Path, commit: str) -> tuple[str, ...] | GitError:
        """The remote-tracking branches and tags whose history holds ``commit``: none means work only here."""
        return self._query(
            ["for-each-ref", "--format=%(refname)", f"--contains={commit}", "refs/remotes", "refs/tags"], folder
        )

    def local_commits(self, folder: Path, commit: str, limit: int) -> tuple[str, ...] | GitError:
        """The commits of ``commit``'s history on no remote-tracking branch and no tag (``1a2b3c4 subject``), the
        newest first, at most ``limit``: work found only here."""
        return self._query(
            ["log", "--format=%h %s", f"--max-count={limit}", commit, "--not", "--remotes", "--tags"], folder
        )

    def known_refs(self, folder: Path) -> tuple[str, ...] | GitError:
        """The remote's branches (``origin/`` dropped) and the tags this clone knows, by name; no network."""
        listed = self._query(
            ["for-each-ref", "--format=%(refname:lstrip=2)", "refs/remotes/origin", "refs/tags"], folder
        )
        if isinstance(listed, GitFailed | Stopped):
            return listed
        names = (n.removeprefix("origin/") for n in listed if n and n != "origin/HEAD" and n != "HEAD")
        return tuple(sorted(set(names)))

    def status(self, folder: Path) -> RepoState | GitError:
        """Branch, upstream, ahead / behind and changed paths, from the local state only."""
        listed = self._query(["status", "--porcelain=v2", "--branch", "-z", "--untracked-files=normal"], folder)
        if isinstance(listed, GitFailed | Stopped):
            return listed
        return parse_status("\n".join(listed))


def is_shallow(folder: Path) -> bool:
    """A repository with only part of its history (``--depth``)."""
    return (folder / ".git" / "shallow").is_file()


def parse_status(text: str) -> RepoState:
    """``git status --porcelain=v2 --branch -z``: headers, then one record per changed path (NUL-separated)."""
    commit: str | None = None
    branch: str | None = None
    upstream: str | None = None
    ahead = behind = 0
    changes: list[str] = []
    untracked: list[str] = []
    records = iter(text.split("\0"))
    for record in records:
        if record.startswith("# branch.oid "):
            oid = record.removeprefix("# branch.oid ")
            commit = None if oid == "(initial)" else oid
        elif record.startswith("# branch.head "):
            head = record.removeprefix("# branch.head ")
            branch = None if head == "(detached)" else head
        elif record.startswith("# branch.upstream "):
            upstream = record.removeprefix("# branch.upstream ")
        elif record.startswith("# branch.ab "):
            plus, minus = record.removeprefix("# branch.ab ").split()
            ahead, behind = int(plus), -int(minus)
        elif record.startswith("1 "):
            changes.append(record.split(" ", 8)[8])
        elif record.startswith("2 "):
            changes.append(record.split(" ", 9)[9])
            next(records, None)  # the path it was renamed or copied from
        elif record.startswith("u "):
            changes.append(record.split(" ", 10)[10])
        elif record.startswith("? "):
            changes.append(record[2:])
            untracked.append(record[2:])
    return RepoState(
        commit=commit,
        branch=branch,
        upstream=upstream,
        ahead=ahead,
        behind=behind,
        changes=tuple(changes),
        untracked=tuple(untracked),
    )
