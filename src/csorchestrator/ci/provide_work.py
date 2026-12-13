"""The work of a recipe's providers in a variant, from plain values: on a developer's machine the provide step's
(``backends.local_provide``), on a runner ``csorchestrator-ci provide``. Their releases, each in a folder: one of this
machine (``[providers.<name>] folder``), else the one of the workspace its GitHub release is downloaded into.

The chain resolved first (``providing.resolve``: every manifest read once, downloaded when it is not there; the
archives of a folder of this machine checked, there with the sha256 of the manifest), every problem reported at once.
Then a line per provider (its variant, why, the trail that reached it), the archives needed downloaded (one there with
the sha256 of the manifest is kept: no network) and each package into ``<workspace>/libs/<variant>/<package>``, a line
each; one already there from the same archive is left as it is. What they need of the system is written beside them, for
the command that installs it (``ci.system_work``); ``system_needs`` says it before, from the manifests.
"""

import json
import shutil
import tarfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path, PurePath, PurePosixPath
from typing import assert_never

from csorchestrator.ci.release_work import file_sha256
from csorchestrator.domain.configuration import describe_configurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.providing import Unpack, Wanted, download_folder, libs_folder, release_url, resolve
from csorchestrator.domain.release import Manifest, manifest_file_name, manifest_from_data
from csorchestrator.domain.result import Result
from csorchestrator.domain.system import SystemPackage, packages_data, system_file
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.download import Downloaded, DownloadFailed, NotThere, download
from csorchestrator.foundation.process import Stopped

PROVIDED = ".csOrchestratorProvided"
"""In an unpacked package's folder: the sha256 of the archive it came from."""


class ProvideCode(StrEnum):
    NO_SOURCE = "provide.no-source"
    MANIFEST = "provide.manifest"
    OTHER_RELEASE = "provide.other-release"
    ARCHIVE = "provide.archive"
    DOWNLOAD = "provide.download"
    LOCAL_RELEASE = "provide.local-release"
    FOLDER_UNUSED = "provide.folder-unused"
    WRITE = "provide.write"
    STOPPED = "provide.stopped"


@dataclass(frozen=True, kw_only=True)
class ProvideWork:
    """The packages ``wanted``, into the ``workspace``; ``folders``: the releases of this machine, by provider."""

    wanted: Wanted
    workspace: PurePath
    folders: tuple[tuple[str, Path], ...] = ()


@dataclass(frozen=True)
class _Doing:
    """A piece of work as it goes: where its lines go, its stop."""

    work: ProvideWork
    token: CancellationToken
    say: Callable[[str], object]

    @property
    def workspace(self) -> Path:
        return Path(self.work.workspace)

    def folder(self, provider: str) -> Path | None:
        return dict(self.work.folders).get(provider)


_DOWNLOADING = threading.Lock()
"""The variants' steps run at the same time and share the downloads (a manifest, the headers): one at a time."""


def system_needs(
    work: ProvideWork, token: CancellationToken, say: Callable[[str], object]
) -> Result[tuple[SystemPackage, ...]]:
    """What the packages of ``work`` need of the system: from the manifests alone, no archive downloaded."""
    doing = _Doing(work, token, say)
    resolved = resolve(work.wanted, lambda name, version: _manifest(doing, name, version))
    return Result.success(resolved.value.system) if resolved.value is not None else Result.failure(resolved.errors)


def make_provide(work: ProvideWork, token: CancellationToken, say: Callable[[str], object]) -> Result[None]:
    """The packages in place, a line of each as it comes (``say``)."""
    doing = _Doing(work, token, say)
    resolved = resolve(
        work.wanted,
        lambda name, version: _manifest(doing, name, version),
        lambda u: _archive(u, folder) if (folder := doing.folder(u.provider)) is not None else [],
    )
    if resolved.value is None:
        return Result.failure(resolved.errors)
    chain = resolved.value
    warnings = list(resolved.diagnostics)  # what was picked (info), what is declared and unused
    reached = {p.provider for p in chain.providers}
    warnings += [
        Diagnostic.warning(
            ProvideCode.LOCAL_RELEASE,
            f"{p.provider} {p.version} from {doing.folder(p.provider)}: a release of this machine, not a published one",
            hint=f"for this machine only: [providers.{p.provider}] folder in cs-workspace.local.toml",
        )
        for p in chain.providers
        if doing.folder(p.provider) is not None
    ]
    warnings += [
        Diagnostic.warning(
            ProvideCode.FOLDER_UNUSED,
            f"a release folder for {name}, which no provider of this build reaches",
            hint=f"[providers.{name}] in cs-workspace.local.toml: a provider's name, as its manifest says it",
        )
        for name, _ in work.folders
        if name not in reached
    ]
    for picked in chain.providers:
        doing.say(picked.describe())
    versions = {p.provider: p.version for p in chain.providers}
    for unpack in chain.packages:
        place = libs_folder(work.wanted.variant) / unpack.name
        version = versions[unpack.provider]
        folder = doing.folder(unpack.provider)
        if folder is None:
            folder = doing.workspace / download_folder(unpack.provider, version)
            problems = _downloaded_archive(doing, unpack, version)
            if problems:
                return Result.failure(problems)
        unpacked = _unpack(folder / unpack.built.archive, doing.workspace / place, unpack.built.sha256)
        if unpacked.value is None:
            return Result.failure(unpacked.errors)
        state = "unpacked" if unpacked.value else "up to date"
        configurations = describe_configurations(unpack.built.configurations)
        doing.say(f"  {unpack.name} {unpack.built.version} ({configurations}): {place}, {state}")
    file = doing.workspace / system_file(work.wanted.variant.name)
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(packages_data(chain.system), indent=2) + "\n", encoding="utf-8")
    except OSError as e:
        return Result.failure([Diagnostic.error(ProvideCode.WRITE, f"cannot write {file}: {e}")])
    return Result.success(None, warnings)


def _manifest(doing: _Doing, provider: str, version: str) -> Result[Manifest]:
    """The manifest of ``provider`` ``version``, from its folder (downloaded there when it is not)."""
    folder = doing.folder(provider)
    name = manifest_file_name(provider, version)
    if folder is None:
        folder = doing.workspace / download_folder(provider, version)
        with _DOWNLOADING:
            problem = None if (folder / name).is_file() else _download(doing, provider, version, name)
        if problem is not None:
            return Result.failure([problem])
    file = folder / name
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return _failure(ProvideCode.MANIFEST, f"cannot read the manifest {file}: {e}")
    read = manifest_from_data(data)
    if read.value is None:
        return Result.failure(
            replace(d, code=ProvideCode.MANIFEST, message=f"{file}: {d.message}") for d in read.errors
        )
    if (read.value.project, read.value.version) != (provider, version):
        return _failure(
            ProvideCode.OTHER_RELEASE,
            f"{file} is the release {read.value.project} {read.value.version}, not {provider} {version}",
        )
    return read


def _failure(code: ProvideCode, message: str, hint: str | None = None) -> Result[Manifest]:
    return Result.failure([Diagnostic.error(code, message, hint=hint)])


def _download(doing: _Doing, provider: str, version: str, file: str) -> Diagnostic | None:
    """``file`` of the GitHub release of ``provider`` into its folder of the workspace; a problem, or ``None``."""
    host = doing.work.wanted.host
    own = f'a release of your own: [providers.{provider}] folder = "..." in cs-workspace.local.toml'
    if host is None:
        message = f"{provider} {version}: the recipe does not say where its GitHub release is, and no folder is given"
        return Diagnostic.error(
            ProvideCode.NO_SOURCE, message, hint=f'Project(..., git="https://github.com/..."), or {own}'
        )
    url = release_url(host, provider, version, file)
    doing.say(f"downloading {url}")
    found = download(url, doing.workspace / download_folder(provider, version) / file, doing.token)
    match found:
        case Downloaded():
            return None
        case NotThere():
            message = f"{provider} {version} has no {file}: not at {url}"
            hint = f"a release made of the tag v{version}, in a public repository; or {own}"
            return Diagnostic.error(ProvideCode.DOWNLOAD, message, hint=hint)
        case DownloadFailed(why=why):
            return Diagnostic.error(ProvideCode.DOWNLOAD, f"cannot download {url}: {why}")
        case Stopped():
            return Diagnostic.error(ProvideCode.STOPPED, "download stopped on request")
        case _:  # pragma: no cover - every outcome is matched above
            assert_never(found)


def _downloaded_archive(doing: _Doing, unpack: Unpack, version: str) -> list[Diagnostic]:
    """The archive of ``unpack`` in the downloads, checked: downloaded unless the right one is there."""
    folder = doing.workspace / download_folder(unpack.provider, version)
    with _DOWNLOADING:
        if not _archive(unpack, folder):
            return []
        problem = _download(doing, unpack.provider, version, unpack.built.archive)
        return [problem] if problem is not None else _archive(unpack, folder)


def _archive(unpack: Unpack, folder: Path) -> list[Diagnostic]:
    """The problem of the archive of ``unpack`` in ``folder``: not there, or another file than the manifest's."""
    archive = folder / unpack.built.archive
    what = f"{unpack.name} of {unpack.provider}"
    if not archive.is_file():
        return [Diagnostic.error(ProvideCode.ARCHIVE, f"{what}: {archive} is not there")]
    if file_sha256(archive) != unpack.built.sha256:
        message = f"{what}: {archive} is not the archive of the manifest (its sha256 differs)"
        return [Diagnostic.error(ProvideCode.ARCHIVE, message)]
    return []


def _unpack(archive: Path, target: Path, sha256: str) -> Result[bool]:
    """``archive`` into ``target`` (made again), unless ``target`` came from it already: whether it was unpacked."""
    marker = target / PROVIDED
    try:
        if marker.is_file() and marker.read_text(encoding="utf-8").strip() == sha256:
            return Result.success(False)
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        with tarfile.open(archive) as tar:
            members = tar.getmembers()
            unsafe = next((m.name for m in members if not _inside(m)), None)
            if unsafe is not None:
                message = (
                    f"{archive}: {unsafe!r} would be written outside {target}, or is not a file, a folder or a link"
                )
                return Result.failure([Diagnostic.error(ProvideCode.ARCHIVE, message)])
            tar.extractall(target, members)  # noqa: S202 - every member checked above
        marker.write_text(sha256 + "\n", encoding="utf-8")
    except (OSError, tarfile.TarError) as e:
        return Result.failure([Diagnostic.error(ProvideCode.WRITE, f"cannot unpack {archive} into {target}: {e}")])
    return Result.success(True)


def _inside(member: tarfile.TarInfo) -> bool:
    """A file, a folder or a link, in the folder it is unpacked into (its link too): what ``tarfile``'s ``data``
    filter allows, which Python 3.11's first releases do not have."""
    if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
        return False
    path = PurePosixPath(member.name)
    if path.is_absolute() or ".." in path.parts:
        return False
    if member.issym():
        target = path.parent / member.linkname
        return not PurePosixPath(member.linkname).is_absolute() and _depth(target) >= 0
    if member.islnk():
        link = PurePosixPath(member.linkname)
        return not link.is_absolute() and ".." not in link.parts
    return True


def _depth(path: PurePosixPath) -> int:
    """How deep ``path`` is under the folder (``..`` going up); negative: outside it."""
    depth = 0
    for part in path.parts:
        depth += -1 if part == ".." else 0 if part == "." else 1
        if depth < 0:
            return depth
    return depth
