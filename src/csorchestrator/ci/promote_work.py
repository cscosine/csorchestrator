"""A release under another version, each piece said by plain values: ``StampWork``, ``PromoteWork``. Nothing is built,
no archive changes: their names and the manifest's versions do (``domain.release.stamped``).

Stamp: the release a run made (its recipe says the final version, ``1.2.0``) as the candidate its tag says
(``1.2.0-rc2``), to be published.

Promote: the final release ``1.2.0``, from the last candidate of it published on the commit its tag is on. The tags
from the remote; the candidate's files from its GitHub release, each archive checked against the manifest. A provider
that was a candidate too becomes the final it was promoted to: released already, and from that very candidate (its
packages are those this one was built against), else an error that says what to release first.
"""

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePath
from typing import Any, assert_never

from csorchestrator.ci.archive import file_sha256
from csorchestrator.ci.release_notes import release_notes
from csorchestrator.ci.release_work import Said
from csorchestrator.ci.summary import add, release_text
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.providing import release_url
from csorchestrator.domain.release import (
    MANIFEST_SUFFIX,
    Candidate,
    Manifest,
    candidate_of,
    is_prerelease,
    manifest_data,
    manifest_file_name,
    manifest_from_data,
    release_tag,
    stamped,
)
from csorchestrator.domain.result import Result
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.download import Download, Downloaded, DownloadFailed, NotThere, download
from csorchestrator.foundation.git import Git, GitFailed
from csorchestrator.foundation.process import Stopped


class PromoteCode(StrEnum):
    NO_RELEASE = "promote.no-release"
    MANIFEST = "promote.manifest"
    NEWER = "promote.newer"
    NOT_A_CANDIDATE = "promote.not-a-candidate"
    TAGS = "promote.tags"
    NO_CANDIDATE = "promote.no-candidate"
    PROVIDER = "promote.provider"
    DOWNLOAD = "promote.download"
    ARCHIVE = "promote.archive"
    WRITE = "promote.write"
    STOPPED = "promote.stopped"


@dataclass(frozen=True, kw_only=True)
class StampWork:
    """The release in the folder ``release``, as ``version``, a candidate of its own, in ``out``; ``notes``: the file
    its notes are written to (Markdown), outside of ``out``, whose files are all the release's, with the links to
    the files of the release in ``repository`` (its URL)."""

    release: PurePath
    version: str
    out: PurePath
    notes: PurePath | None = None
    repository: str | None = None


@dataclass(frozen=True, kw_only=True)
class PromoteWork:
    """The final release ``project`` ``version`` of ``repository`` (its URL; the providers' beside it), in ``out``;
    ``notes``: as ``StampWork``'s."""

    project: str
    version: str
    repository: str
    out: PurePath
    notes: PurePath | None = None


@dataclass(frozen=True)
class _Doing:
    work: PromoteWork
    token: CancellationToken
    say: Callable[[str], object]


def _error(code: PromoteCode, message: str, hint: str | None = None) -> Result[Any]:
    return Result.failure([Diagnostic.error(code, message, hint=hint)])


def _newer(manifest: Manifest) -> Result[Any]:
    """Written again by this csorchestrator, the manifest would lose what it does not know."""
    message = f"{manifest.project} {manifest.version} was made by a newer csorchestrator, not known here: "
    return _error(PromoteCode.NEWER, message + ", ".join(manifest.not_known), "use the csorchestrator that made it")


def _write_notes(manifest: Manifest, file: PurePath | None, repository: str | None) -> None:
    if file is not None and repository is not None:
        Path(file).write_text(release_notes(manifest, repository), encoding="utf-8", newline="\n")


# --- stamp ---


def make_stamp(work: StampWork) -> Result[Said]:
    release, out = Path(work.release), Path(work.out)
    files = sorted(release.glob("*" + MANIFEST_SUFFIX))
    if len(files) != 1:
        return _error(PromoteCode.NO_RELEASE, f"{'several manifests' if files else 'no manifest'} in {release}")
    read = _read(files[0])
    if read.value is None:
        return Result.failure(read.errors)
    if read.value.not_known:
        return _newer(read.value)
    candidate = candidate_of(work.version)
    if candidate is None or candidate.final != read.value.version:
        message = f"{work.version} is not a candidate of {read.value.project} {read.value.version}"
        return _error(PromoteCode.NOT_A_CANDIDATE, message, f"a version as {Candidate(read.value.version, 1).version}")
    found = stamped(read.value, work.version)
    try:
        _made_again(out)
        for old, new in found.archives.items():
            shutil.copyfile(release / old, out / new)
        _write(found.manifest, out)
        _write_notes(found.manifest, work.notes, work.repository)
    except OSError as e:
        return _error(PromoteCode.WRITE, f"cannot write the release in {out}: {e}")
    return Result.success((f"{out}: {found.manifest.file_name}, {len(found.archives)} archives",))


# --- promote ---


def make_promote(
    work: PromoteWork, token: CancellationToken, say: Callable[[str], object], summary: Path | None = None
) -> Result[Said]:
    """``summary``: as ``make_release``'s."""
    doing, out = _Doing(work, token, say), Path(work.out)
    try:
        _made_again(out)
        promoted = _candidate(doing, out)
        if promoted.value is None:
            return Result.failure(promoted.errors)
        manifest = promoted.value
        if manifest.not_known:
            return _newer(manifest)
        say(f"promoting {work.project} {manifest.version} to {work.version}")
        providers = _providers(doing, manifest, out)
        if providers.value is None:
            return Result.failure(providers.errors)
        found = stamped(manifest, work.version, providers.value, promoted_from=manifest.version)
        sums = dict(pair for record in manifest.variants.values() for pair in record.archives)
        for old, new in found.archives.items():
            url = _url(doing, work.project, manifest.version, old)
            say(f"downloading {url}")
            problem = _problem(url, download(url, out / new, token))
            if problem is not None:
                return Result.failure([problem])
            if file_sha256(out / new) != sums[old]:
                return _error(PromoteCode.ARCHIVE, f"{url} is not the archive of its manifest (its sha256 differs)")
        _write(found.manifest, out)
        _write_notes(found.manifest, work.notes, work.repository)
    except OSError as e:
        return _error(PromoteCode.WRITE, f"cannot write the release in {out}: {e}")
    if summary is not None:
        add(summary, release_text(found.manifest))
    return Result.success(
        (
            f"{out}: {found.manifest.file_name}, {len(found.archives)} archives, promoted from {manifest.version}",
            *(f"built against {name} {version}" for name, version in found.manifest.expected.providers.items()),
        )
    )


def _candidate(doing: _Doing, out: Path) -> Result[Manifest]:
    """The last candidate published on the commit of the final's tag: its manifest."""
    work = doing.work
    tag = release_tag(work.version)
    tags = Git(doing.token).ls_remote_tags(work.repository, f"{tag}*")
    if isinstance(tags, Stopped):
        return _stopped()
    if isinstance(tags, GitFailed):
        return _error(PromoteCode.TAGS, f"the tags of {work.repository} are not known: {tags.describe()}")
    commit = tags.get(tag)
    if commit is None:
        return _error(PromoteCode.TAGS, f"{work.repository} has no tag {tag}")
    every = [c for name in tags if (c := candidate_of(name.removeprefix("v"))) and c.final == work.version]
    here = sorted((c for c in every if tags[release_tag(c.version)] == commit), reverse=True)
    for candidate in here:
        read = _manifest(doing, work.project, candidate.version, out)
        if read.errors:
            return Result.failure(read.errors)
        if read.value is not None:
            return Result.success(read.value)
        doing.say(f"{release_tag(candidate.version)} is on this commit and has no release: not published")
    following = Candidate(work.version, max((c.number for c in every), default=0) + 1)
    message = f"{tag} promotes a release candidate, and none is published on its commit {commit[:12]}"
    if here:
        hint = f"let the run of {release_tag(here[0].version)} publish it, then run this job again"
    else:
        hint = f"tag {release_tag(following.version)} on this commit; when its run has published it, run this job again"
    return _error(PromoteCode.NO_CANDIDATE, message, hint)


def _providers(doing: _Doing, manifest: Manifest, out: Path) -> Result[dict[str, str]]:
    """The final of each provider that was a candidate, every problem at once."""
    finals: dict[str, str] = {}
    problems: list[Diagnostic] = []
    for name, version in manifest.expected.providers.items():
        if not is_prerelease(version):
            continue
        against = f"{manifest.project} {manifest.version} is built against {name} {version}"
        candidate = candidate_of(version)
        if candidate is None:
            hint = f"a new candidate, built against a release of {name}"
            message = f"{against}, a pre-release that becomes no final"
            problems.append(Diagnostic.error(PromoteCode.PROVIDER, message, hint=hint))
            continue
        final = candidate.final
        read = _manifest(doing, name, final, out)
        if read.errors:
            problems += read.errors
        elif read.value is None:
            hint = f"release {name} {final} first ({release_tag(final)} where {release_tag(version)} is),"
            hint += " then run this job again"
            problems.append(
                Diagnostic.error(PromoteCode.PROVIDER, f"{against}, and {final} is not released", hint=hint)
            )
        elif read.value.promoted_from != version:
            origin = read.value.promoted_from or "no candidate"
            message = f"{against}, and {name} {final} was promoted from {origin}"
            hint = f"a new candidate, built against {name} {final}"
            problems.append(Diagnostic.error(PromoteCode.PROVIDER, message, hint=hint))
        else:
            finals[name] = final
    return Result.failure(problems) if problems else Result.success(finals)


def _url(doing: _Doing, project: str, version: str, file: str) -> str:
    """A file of a release of this repository, or of a provider's, beside it."""
    host, _, own = doing.work.repository.rpartition("/")
    return release_url(host, own if project == doing.work.project else project, version, file)


def _manifest(doing: _Doing, project: str, version: str, out: Path) -> Result[Manifest | None]:
    """The manifest of a GitHub release; ``None``: there is no such release."""
    name = manifest_file_name(project, version)
    url, file = _url(doing, project, version, name), out / name
    found = download(url, file, doing.token)
    if isinstance(found, NotThere):
        return Result.success(None)
    problem = _problem(url, found)
    if problem is not None:
        return Result.failure([problem])
    read = _read(file)
    file.unlink()  # not of the release made here
    if read.value is not None and (read.value.project, read.value.version) != (project, version):
        message = f"{url} is the release {read.value.project} {read.value.version}, not {project} {version}"
        return _error(PromoteCode.MANIFEST, message)
    return Result(read.value, read.diagnostics)


def _problem(url: str, found: Download) -> Diagnostic | None:
    match found:
        case Downloaded():
            return None
        case NotThere():
            return Diagnostic.error(PromoteCode.DOWNLOAD, f"{url} is not there")
        case DownloadFailed(why=why):
            return Diagnostic.error(PromoteCode.DOWNLOAD, f"cannot download {url}: {why}")
        case Stopped():
            return _stopped().errors[0]
        case _:  # pragma: no cover - mypy proves every outcome is matched
            assert_never(found)


def _stopped() -> Result[Any]:
    return _error(PromoteCode.STOPPED, "stopped on request")


# --- a release's folder ---


def _made_again(folder: Path) -> None:
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)


def _read(file: Path) -> Result[Manifest]:
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return _error(PromoteCode.MANIFEST, f"cannot read the manifest {file}: {e}")
    read = manifest_from_data(data)
    if read.value is None:
        return Result.failure(
            [Diagnostic.error(PromoteCode.MANIFEST, f"{file.name}: {d.message}", hint=d.hint) for d in read.errors]
        )
    return read


def _write(manifest: Manifest, out: Path) -> None:
    text = json.dumps(manifest_data(manifest), indent=2) + "\n"
    (out / manifest.file_name).write_text(text, encoding="utf-8")
