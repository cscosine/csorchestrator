"""The local handler of ``ProvideStep``: a provider's release read from a folder of this machine.

Everything is checked before anything is unpacked, and every problem reported at once, each naming its package: the
manifest (of the provider and version asked), the release's variant (this one, else its generic twin), each package
the recipe names and those it depends on (in the release, in the variant, with the configurations a multi-config
consumer builds, its archive there with the sha256 of the manifest). Then each package into
``<workspace>/libs/<variant>/<package>``, one line each; one already there from the same archive is left as it is.
"""

import json
import shutil
import tarfile
from dataclasses import replace
from enum import StrEnum
from pathlib import Path, PurePosixPath

from csorchestrator.backends.local import LocalContext
from csorchestrator.backends.local_release import file_sha256
from csorchestrator.domain.claims import Claim, Folder
from csorchestrator.domain.configuration import describe_configurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Package
from csorchestrator.domain.providing import ProvideStep, libs_folder
from csorchestrator.domain.release import Manifest, PackageBuilt, manifest_file_name, manifest_from_data
from csorchestrator.domain.result import Result

PROVIDED = ".csOrchestratorProvided"
"""In an unpacked package's folder: the sha256 of the archive it came from."""


class ProvideCode(StrEnum):
    NO_SOURCE = "provide.no-source"
    MANIFEST = "provide.manifest"
    OTHER_RELEASE = "provide.other-release"
    VARIANT_MISSING = "provide.variant-missing"
    PACKAGE_UNKNOWN = "provide.package-unknown"
    PACKAGE_MISSING = "provide.package-missing"
    CONFIGURATION = "provide.configuration"
    ARCHIVE = "provide.archive"
    LOCAL_RELEASE = "provide.local-release"
    WRITE = "provide.write"


def run_provide(step: ProvideStep, context: LocalContext) -> Result[None]:
    what = f"{step.provider} {step.version}"
    variant = step.variant
    assert variant is not None  # validate says so before any run
    if step.folder is None:
        return _failure(
            step,
            ProvideCode.NO_SOURCE,
            f"{what}: no release folder, and the download of its GitHub release is not there yet (S3g)",
            hint=f'a release of your own: [providers.{step.provider}] folder = "..." in cs-workspace.local.toml',
        )
    manifest = _manifest(step, step.folder)
    if manifest.value is None:
        return Result.failure(manifest.errors)
    chosen = next((c for c in step.candidates if c in manifest.value.variants), None)
    if chosen is None:
        variants = ", ".join(manifest.value.variants) or "none"
        twin_too = " or of its generic twin" if len(step.candidates) > 1 else ""
        return _failure(
            step,
            ProvideCode.VARIANT_MISSING,
            f"{what} has no package of {variant.name}{twin_too}",
            hint=f"its variants: {variants}",
        )
    found = _packages(step, manifest.value, chosen, step.folder)
    if isinstance(found, Result):
        return found
    local = Diagnostic.warning(
        ProvideCode.LOCAL_RELEASE,
        f"{what} from {step.folder}: a release of this machine, not a published one",
        step=step.key,
        hint=f"for this machine only: [providers.{step.provider}] folder in cs-workspace.local.toml",
    )
    twin = "" if chosen == variant.name else f" (from {chosen}, the generic twin)"
    workspace = context.info.workspace
    for name, built in found:
        place = libs_folder(variant) / name
        claimed = context.claim(Claim(Folder(place), f"{name} of {what}"))
        if not claimed.ok:
            return Result.failure(claimed.errors)
        unpacked = _unpack(step.folder / built.archive, workspace / place, built.sha256)
        if unpacked.value is None:
            return Result.failure(replace(d, step=step.key) for d in unpacked.errors)
        state = "unpacked" if unpacked.value else "up to date"
        configurations = describe_configurations(built.configurations)
        context.output(f"{name} {built.version} ({configurations}): {place}, {state}{twin}")
    return Result.success(None, (local,))


def _failure(step: ProvideStep, code: ProvideCode, message: str, hint: str | None = None) -> Result[None]:
    return Result.failure([Diagnostic.error(code, message, step=step.key, hint=hint)])


def _manifest(step: ProvideStep, folder: Path) -> Result[Manifest]:
    file = folder / manifest_file_name(step.provider, step.version)
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return _failure(step, ProvideCode.MANIFEST, f"cannot read the manifest {file}: {e}")  # type: ignore[return-value]
    read = manifest_from_data(data)
    if read.value is None:
        return Result.failure(
            replace(d, step=step.key, code=ProvideCode.MANIFEST, message=f"{file}: {d.message}") for d in read.errors
        )
    if (read.value.project, read.value.version) != (step.provider, step.version):
        return _failure(  # type: ignore[return-value]
            step,
            ProvideCode.OTHER_RELEASE,
            f"{file} is the release {read.value.project} {read.value.version}, not {step.provider} {step.version}",
        )
    return read


def _packages(
    step: ProvideStep, manifest: Manifest, chosen: str, folder: Path
) -> list[tuple[str, PackageBuilt]] | Result[None]:
    """The packages to unpack, those named first then what they depend on; or every problem found."""
    problems: list[Diagnostic] = []
    specs = manifest.expected.packages

    def error(code: ProvideCode, message: str, hint: str | None = None) -> None:
        problems.append(Diagnostic.error(code, message, step=step.key, hint=hint))

    for name in step.packages:
        if name not in specs:
            error(
                ProvideCode.PACKAGE_UNKNOWN,
                f"{name}: not a package of {step.provider} {step.version}",
                hint="its packages: " + ", ".join(specs),
            )
    order: list[str] = []
    waiting = [n for n in step.packages if n in specs]
    while waiting:
        name = waiting.pop(0)
        if name not in order:
            order.append(name)
            waiting += [d for d in specs[name].depends if d in specs]
    found: list[tuple[str, PackageBuilt]] = []
    for name in order:
        spec = specs[name]
        part = chosen if spec.kind is Package.BINARIES else manifest.expected.headers_from.get(step.system)
        record = manifest.variants.get(part) if part is not None else None
        built = record.packages.get(name) if record is not None else None
        if built is None:
            where = chosen if spec.kind is Package.BINARIES else f"the {step.system} headers"
            error(ProvideCode.PACKAGE_MISSING, f"{name}: no package in {where} of the release (a partial release)")
            continue
        missing = [c for c in step.configurations_needed if c not in built.configurations]
        if spec.kind is Package.BINARIES and missing:
            error(
                ProvideCode.CONFIGURATION,
                f"{name} {built.version} has no {describe_configurations(missing)} (it has"
                f" {describe_configurations(built.configurations)}): a multi-config build configures every"
                f" configuration it builds",
                hint="build fewer configurations here, or release them in the provider",
            )
        archive = folder / built.archive
        if not archive.is_file():
            error(ProvideCode.ARCHIVE, f"{name}: {archive} is not there")
        elif file_sha256(archive) != built.sha256:
            error(ProvideCode.ARCHIVE, f"{name}: {archive} is not the archive of the manifest (its sha256 differs)")
        else:
            found.append((name, built))
    return Result.failure(problems) if problems else found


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
