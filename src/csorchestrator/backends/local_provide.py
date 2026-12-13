"""The local handler of ``ProvideStep``: the providers' releases, each in a folder: one of this machine
(``[providers.<name>] folder``), else the one of the workspace its GitHub release is downloaded into.

The chain resolved first (``providing.resolve``: every manifest read once, downloaded when it is not there; the
archives of a folder of this machine checked, there with the sha256 of the manifest), every problem reported at once.
Then a line per provider (its variant, why, the trail that reached it), the archives needed downloaded (one there with
the sha256 of the manifest is kept: no network) and each package into ``<workspace>/libs/<variant>/<package>``, a line
each; one already there from the same archive is left as it is.
"""

import json
import shutil
import tarfile
import threading
from dataclasses import replace
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import assert_never

from csorchestrator.backends.local import LocalCode, LocalContext
from csorchestrator.ci.release_work import file_sha256
from csorchestrator.domain.configuration import describe_configurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.providing import ProvideStep, Unpack, download_folder, libs_folder, release_url, resolve
from csorchestrator.domain.release import Manifest, manifest_file_name, manifest_from_data
from csorchestrator.domain.result import Result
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


_DOWNLOADING = threading.Lock()
"""The variants' steps run at the same time and share the downloads (a manifest, the headers): one at a time."""


def run_provide(step: ProvideStep, context: LocalContext) -> Result[None]:
    variant = step.variant
    assert variant is not None  # validate says so before any run
    resolved = resolve(
        step,
        lambda name, version: _manifest(step, name, version, context),
        lambda u: _archive(step, u, folder) if (folder := step.folder(u.provider)) is not None else [],
    )
    if resolved.value is None:
        return Result.failure(resolved.errors)
    chain = resolved.value
    warnings = list(resolved.diagnostics)  # what was picked (info), what is declared and unused
    reached = {p.provider for p in chain.providers}
    warnings += [
        Diagnostic.warning(
            ProvideCode.LOCAL_RELEASE,
            f"{p.provider} {p.version} from {step.folder(p.provider)}: a release of this machine, not a published one",
            step=step.key,
            hint=f"for this machine only: [providers.{p.provider}] folder in cs-workspace.local.toml",
        )
        for p in chain.providers
        if step.folder(p.provider) is not None
    ]
    warnings += [
        Diagnostic.warning(
            ProvideCode.FOLDER_UNUSED,
            f"a release folder for {name}, which no provider of this build reaches",
            step=step.key,
            hint=f"[providers.{name}] in cs-workspace.local.toml: a provider's name, as its manifest says it",
        )
        for name, _ in step.folders
        if name not in reached
    ]
    for picked in chain.providers:
        context.output(picked.describe())
    workspace = context.info.workspace
    versions = {p.provider: p.version for p in chain.providers}
    for unpack in chain.packages:
        place = libs_folder(variant) / unpack.name
        version = versions[unpack.provider]
        folder = step.folder(unpack.provider)
        if folder is None:
            folder = workspace / download_folder(unpack.provider, version)
            problems = _downloaded_archive(step, unpack, version, context)
            if problems:
                return Result.failure(problems)
        unpacked = _unpack(folder / unpack.built.archive, workspace / place, unpack.built.sha256)
        if unpacked.value is None:
            return Result.failure(replace(d, step=step.key) for d in unpacked.errors)
        state = "unpacked" if unpacked.value else "up to date"
        configurations = describe_configurations(unpack.built.configurations)
        context.output(f"  {unpack.name} {unpack.built.version} ({configurations}): {place}, {state}")
    return Result.success(None, warnings)


def _manifest(step: ProvideStep, provider: str, version: str, context: LocalContext) -> Result[Manifest]:
    """The manifest of ``provider`` ``version``, from its folder (downloaded there when it is not)."""
    folder = step.folder(provider)
    name = manifest_file_name(provider, version)
    if folder is None:
        folder = context.info.workspace / download_folder(provider, version)
        with _DOWNLOADING:
            problem = None if (folder / name).is_file() else _download(step, provider, version, name, context)
        if problem is not None:
            return Result.failure([problem])
    file = folder / name
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return _failure(step, ProvideCode.MANIFEST, f"cannot read the manifest {file}: {e}")
    read = manifest_from_data(data)
    if read.value is None:
        return Result.failure(
            replace(d, step=step.key, code=ProvideCode.MANIFEST, message=f"{file}: {d.message}") for d in read.errors
        )
    if (read.value.project, read.value.version) != (provider, version):
        return _failure(
            step,
            ProvideCode.OTHER_RELEASE,
            f"{file} is the release {read.value.project} {read.value.version}, not {provider} {version}",
        )
    return read


def _failure(step: ProvideStep, code: ProvideCode, message: str, hint: str | None = None) -> Result[Manifest]:
    return Result.failure([Diagnostic.error(code, message, step=step.key, hint=hint)])


def _download(step: ProvideStep, provider: str, version: str, file: str, context: LocalContext) -> Diagnostic | None:
    """``file`` of the GitHub release of ``provider`` into its folder of the workspace; a problem, or ``None``."""
    own = f'a release of your own: [providers.{provider}] folder = "..." in cs-workspace.local.toml'
    if step.host is None:
        message = f"{provider} {version}: the recipe does not say where its GitHub release is, and no folder is given"
        return Diagnostic.error(
            ProvideCode.NO_SOURCE, message, step=step.key, hint=f'Project(..., git="https://github.com/..."), or {own}'
        )
    url = release_url(step.host, provider, version, file)
    context.output(f"downloading {url}")
    found = download(url, context.info.workspace / download_folder(provider, version) / file, context.info.token)
    match found:
        case Downloaded():
            return None
        case NotThere():
            message = f"{provider} {version} has no {file}: not at {url}"
            hint = f"a release made of the tag v{version}, in a public repository; or {own}"
            return Diagnostic.error(ProvideCode.DOWNLOAD, message, step=step.key, hint=hint)
        case DownloadFailed(why=why):
            return Diagnostic.error(ProvideCode.DOWNLOAD, f"cannot download {url}: {why}", step=step.key)
        case Stopped():
            return Diagnostic.error(LocalCode.PROCESS_INTERRUPTED, "download stopped on request", step=step.key)
        case _:  # pragma: no cover - every outcome is matched above
            assert_never(found)


def _downloaded_archive(step: ProvideStep, unpack: Unpack, version: str, context: LocalContext) -> list[Diagnostic]:
    """The archive of ``unpack`` in the downloads, checked: downloaded unless the right one is there."""
    folder = context.info.workspace / download_folder(unpack.provider, version)
    with _DOWNLOADING:
        if not _archive(step, unpack, folder):
            return []
        problem = _download(step, unpack.provider, version, unpack.built.archive, context)
        return [problem] if problem is not None else _archive(step, unpack, folder)


def _archive(step: ProvideStep, unpack: Unpack, folder: Path) -> list[Diagnostic]:
    """The problem of the archive of ``unpack`` in ``folder``: not there, or another file than the manifest's."""
    archive = folder / unpack.built.archive
    what = f"{unpack.name} of {unpack.provider}"
    if not archive.is_file():
        return [Diagnostic.error(ProvideCode.ARCHIVE, f"{what}: {archive} is not there", step=step.key)]
    if file_sha256(archive) != unpack.built.sha256:
        message = f"{what}: {archive} is not the archive of the manifest (its sha256 differs)"
        return [Diagnostic.error(ProvideCode.ARCHIVE, message, step=step.key)]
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
