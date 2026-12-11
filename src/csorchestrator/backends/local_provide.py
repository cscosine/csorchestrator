"""The local handler of ``ProvideStep``: the providers' releases read from folders of this machine.

The chain resolved first (``providing.resolve``: every manifest read once, from its provider's folder; every archive
checked, there with the sha256 of its manifest), every problem reported at once. Then a line per provider
(its variant, why, the trail that reached it) and each package into ``<workspace>/libs/<variant>/<package>``, a line
each; one already there from the same archive is left as it is.
"""

import json
import shutil
import tarfile
from dataclasses import replace
from enum import StrEnum
from pathlib import Path, PurePosixPath

from csorchestrator.backends.local import LocalContext
from csorchestrator.backends.local_release import file_sha256
from csorchestrator.domain.configuration import describe_configurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.providing import ProvideStep, Unpack, libs_folder, resolve
from csorchestrator.domain.release import Manifest, manifest_file_name, manifest_from_data
from csorchestrator.domain.result import Result

PROVIDED = ".csOrchestratorProvided"
"""In an unpacked package's folder: the sha256 of the archive it came from."""


class ProvideCode(StrEnum):
    NO_SOURCE = "provide.no-source"
    MANIFEST = "provide.manifest"
    OTHER_RELEASE = "provide.other-release"
    ARCHIVE = "provide.archive"
    LOCAL_RELEASE = "provide.local-release"
    FOLDER_UNUSED = "provide.folder-unused"
    WRITE = "provide.write"


def run_provide(step: ProvideStep, context: LocalContext) -> Result[None]:
    variant = step.variant
    assert variant is not None  # validate says so before any run
    resolved = resolve(step, lambda name, version: _manifest(step, name, version), lambda u: _archive(step, u))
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
    for unpack in chain.packages:
        place = libs_folder(variant) / unpack.name
        folder = step.folder(unpack.provider)
        assert folder is not None  # every manifest was read from one
        unpacked = _unpack(folder / unpack.built.archive, workspace / place, unpack.built.sha256)
        if unpacked.value is None:
            return Result.failure(replace(d, step=step.key) for d in unpacked.errors)
        state = "unpacked" if unpacked.value else "up to date"
        configurations = describe_configurations(unpack.built.configurations)
        context.output(f"  {unpack.name} {unpack.built.version} ({configurations}): {place}, {state}")
    return Result.success(None, warnings)


def _manifest(step: ProvideStep, provider: str, version: str) -> Result[Manifest]:
    """The manifest of ``provider`` ``version``, from its folder."""
    folder = step.folder(provider)
    if folder is None:
        return _failure(
            step,
            ProvideCode.NO_SOURCE,
            f"{provider} {version}: no release folder, and the download of its GitHub release is not there yet (S3g)",
            hint=f'a release of your own: [providers.{provider}] folder = "..." in cs-workspace.local.toml',
        )
    file = folder / manifest_file_name(provider, version)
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


def _archive(step: ProvideStep, unpack: Unpack) -> list[Diagnostic]:
    folder = step.folder(unpack.provider)
    assert folder is not None  # its manifest was read from it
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
