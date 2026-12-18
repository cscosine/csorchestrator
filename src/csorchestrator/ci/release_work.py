"""The work of a release, each piece said by plain values (``PackageWork``, ``RecordWork``, ``ReleaseWork``): folders,
names, versions.

A package: an install folder as a tar.gz, the same bytes for the same files (entries sorted, no times, owners or
umask in it); its version from the CMake version file it installs (``set(PACKAGE_VERSION "x")``, of the package named
as the repository when there are several), unless given; its configurations, each one declared installed (a
``*Targets-<configuration>.cmake``; a package with none, headers only: the declared ones). Beside the archive,
``<archive's name>.csOrchestratorPackage``: what the record takes of it.

A record: the packages' ``.csOrchestratorPackage``, the deployments' ``.csOrchestratorDeployment``
(``ci.deployment_work``; one made by a build and not in the release is a warning), the sources (commit and local
changes from ``git status``; the ref asked, else the branch, else the tag, else the commit), how it was built.

A release: the variants' parts merged (``release.merge``: its checks; the variants not built a warning locally, a
partial release; on GitHub an error), then its folder made again whole: the manifest and the archives, flat.
"""

import json
import os
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path, PurePath
from typing import Any

from csorchestrator.ci.archive import file_sha256, write_archive
from csorchestrator.ci.deployment_work import deployments_made
from csorchestrator.ci.summary import add, release_text
from csorchestrator.domain.configuration import Configuration, describe_configurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Deployment
from csorchestrator.domain.release import (
    DEPLOYMENT_SUFFIX,
    DEPLOYMENTS,
    PACKAGE_SUFFIX,
    Built,
    DeploymentBuilt,
    Expected,
    PackageBuilt,
    Record,
    Source,
    Where,
    archive_name,
    deployment_from_data,
    manifest_data,
    merge,
    package_data,
    package_file_name,
    package_from_data,
    record_data,
    record_file_name,
    record_from_data,
)
from csorchestrator.domain.result import Result
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.git import Git, GitFailed, RepoState, public_url
from csorchestrator.foundation.process import Stopped
from csorchestrator.foundation.version import csorchestrator_version

VERSION_FILES = ("*ConfigVersion.cmake", "*-config-version.cmake")
_PACKAGE_VERSION = re.compile(r'^\s*set\(\s*PACKAGE_VERSION\s+"([^"]+)"\s*\)', re.MULTILINE)
_TARGETS = "targets-{}.cmake"
"""The end of the name of an exported targets file of one configuration (lower case, as CMake writes it)."""
SHOWN_CHANGES = 10
"""How many changed files of a source a record names."""

Said = tuple[str, ...]
"""What a piece of work did, a line each."""


class ReleaseWorkCode(StrEnum):
    NOT_INSTALLED = "package.not-installed"
    VERSION = "package.version"
    CONFIGURATION = "package.configuration"
    WRITE = "package.write"
    PACKAGE_MISSING = "record.package-missing"
    DEPLOYMENT_MISSING = "record.deployment-missing"
    DEPLOYMENT_NOT_NAMED = "record.deployment-not-named"
    SOURCE = "record.source"
    NO_PART = "release.no-part"


@dataclass(frozen=True, kw_only=True)
class PackageWork:
    """The package of ``repo`` in the release ``project`` ``version``, of its ``install`` folder, in ``out`` (made
    again whole); ``part``: the variant or the system in the archive's name; ``package_version``: given, else
    read."""

    project: str
    version: str
    repo: str
    part: str
    configurations: tuple[Configuration, ...]
    install: PurePath
    out: PurePath
    package_version: str | None = None


@dataclass(frozen=True)
class SourceFolder:
    """A repository built: its name, its folder, the ref asked (``None``: read from the folder)."""

    repo: str
    folder: PurePath
    ref: str | None = None


@dataclass(frozen=True, kw_only=True)
class RecordWork:
    """The record of ``variant``, of the ``packages`` in ``folder`` (``<folder>/<repo>``; ``None``: every one there,
    the release checks none is missing) and the ``deployments`` in ``<folder>/deployments`` (by name; ``None``: the
    same), written in it; ``cscmake``: its ref (none: no csCMake build); ``deploy``: csCMake's deploy folder of the
    variant, looked at for the deployments the recipe does not name."""

    project: str
    version: str
    variant: str
    packages: tuple[str, ...] | None
    sources: tuple[SourceFolder, ...]
    folder: PurePath
    where: Where
    cscmake: str | None = None
    deployments: tuple[str, ...] | None = ()
    deploy: PurePath | None = None


@dataclass(frozen=True, kw_only=True)
class ReleaseWork:
    """The release ``expected``, of the variants' parts in ``parts`` (``<parts>/<variant>``), in ``out``."""

    expected: Expected
    parts: PurePath
    out: PurePath
    where: Where


def _error(code: ReleaseWorkCode, message: str, hint: str | None = None) -> Result[Any]:
    return Result.failure([Diagnostic.error(code, message, hint=hint)])


# --- a package ---


def make_package(work: PackageWork) -> Result[Said]:
    install, out = Path(work.install), Path(work.out)
    if not install.is_dir():
        return _error(
            ReleaseWorkCode.NOT_INSTALLED, f"{work.repo} is not installed ({install})", "run its build's install first"
        )
    given = work.package_version
    version = Result.success(given) if given is not None else package_version(install, work.repo)
    configurations = installed_configurations(install, work.configurations)
    if version.value is None or configurations.value is None:
        return Result.failure((*version.errors, *configurations.errors))
    name = archive_name(work.project, work.version, work.repo, version.value, work.part)
    try:
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        write_archive(install, out / name)
        sha256 = file_sha256(out / name)
        built = PackageBuilt(version.value, configurations.value, name, sha256)
        data = json.dumps(package_data(work.repo, built), indent=2) + "\n"
        (out / package_file_name(name)).write_text(data, encoding="utf-8")
    except OSError as e:
        return _error(ReleaseWorkCode.WRITE, f"cannot write the package of {work.repo} in {out}: {e}")
    return Result.success(
        (f"{name}: {work.repo} {version.value} ({describe_configurations(configurations.value)})", f"sha256 {sha256}")
    )


def package_version(install: Path, repo: str) -> Result[str]:
    """The version a CMake version file of ``install`` sets: the only one, or the one of the package named as
    ``repo`` (case ignored)."""
    found: dict[str, str] = {}  # package name -> version
    for pattern in VERSION_FILES:
        for file in sorted(install.rglob(pattern)):
            match = _PACKAGE_VERSION.search(file.read_text(encoding="utf-8", errors="replace"))
            if match is not None:
                package = file.name.removesuffix("ConfigVersion.cmake").removesuffix("-config-version.cmake")
                found[package] = match.group(1)
    named = [v for p, v in found.items() if p.lower() == repo.lower()]
    if named:
        return Result.success(named[0])
    if len(set(found.values())) == 1:
        return Result.success(next(iter(found.values())))
    if not found:
        problem = f"{repo}: no CMake version file in {install} (a package's version is its CMake package's)"
        hint = "its CMakeLists.txt: project(... VERSION x.y.z), installed by csCMake's cs_install_target"
    else:
        listed = ", ".join(f"{p} {v}" for p, v in found.items())
        problem = f"{repo}: several CMake packages, none named {repo}, of several versions: {listed}"
        hint = None
    return Result.failure([Diagnostic.error(ReleaseWorkCode.VERSION, problem, hint=hint)])


def installed_configurations(install: Path, declared: Sequence[Configuration]) -> Result[tuple[Configuration, ...]]:
    """The ``declared`` configurations, each installed: a ``*Targets-<configuration>.cmake`` in ``install``. None
    of them there (headers only, no compiled target): every declared one."""
    names = [f.lower() for _, _, files in os.walk(install) for f in files if f.endswith(".cmake")]
    present = [c for c in declared if any(n.endswith(_TARGETS.format(c.name.lower())) for n in names)]
    if not present:
        return Result.success(tuple(declared))
    missing = [c for c in declared if c not in present]
    if missing:
        message = (
            f"{describe_configurations(missing)} not installed in {install}: a package holds every configuration its"
            f" build declares (installed: {describe_configurations(present)})"
        )
        return Result.failure([Diagnostic.error(ReleaseWorkCode.CONFIGURATION, message)])
    return Result.success(tuple(declared))


# --- a record ---


def make_record(work: RecordWork, token: CancellationToken) -> Result[Said]:
    folder = Path(work.folder)
    packages: dict[str, PackageBuilt] = {}
    for repo in work.packages if work.packages is not None else _made(folder):
        files = sorted((folder / repo).glob("*" + PACKAGE_SUFFIX)) if (folder / repo).is_dir() else []
        if len(files) != 1:
            many = "no" if not files else "several"
            message = f"{many} {PACKAGE_SUFFIX} of {repo} in {folder / repo}"
            hint = f"make the package of {repo} in {work.variant} first"
            return _error(ReleaseWorkCode.PACKAGE_MISSING, message, hint)
        read = package_from_data(json.loads(files[0].read_text(encoding="utf-8")))
        if read.value is None:
            return Result.failure(read.errors)
        packages[repo] = read.value[1]
    deployments = _deployments(folder / DEPLOYMENTS, work)
    if deployments.value is None:
        return Result.failure(deployments.errors)
    git = Git(token)
    sources: dict[str, Source] = {}
    changed: list[str] = []
    for source in work.sources:
        found = _source(source, git)
        if found.value is None:
            return Result.failure(found.errors)
        sources[source.repo], changes = found.value
        if changes:
            changed.append(f"{source.repo} ({_list(changes)})")
    built = Built(
        where=work.where,
        when=datetime.now(UTC).isoformat(timespec="seconds"),
        csorchestrator=csorchestrator_version(),
        cscmake=work.cscmake,
    )
    record = Record(work.project, work.version, work.variant, built, sources, packages, deployments.value)
    file = folder / record.file_name
    try:
        folder.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(record_data(record), indent=2) + "\n", encoding="utf-8")
    except OSError as e:
        return _error(ReleaseWorkCode.WRITE, f"cannot write {file}: {e}")
    deployed = f", {len(record.deployments)} deployments" if record.deployments else ""
    said = [f"{file}: {len(packages)} packages{deployed}, {len(sources)} sources"]
    if changed:
        said.append("built with local changes: " + ", ".join(changed))
    return Result.success(tuple(said), _not_named(work, record))


def _deployments(folder: Path, work: RecordWork) -> Result[dict[str, tuple[DeploymentBuilt, ...]]]:
    names = work.deployments
    if names is None:
        names = tuple(sorted(p.parent.name for p in folder.glob("*/*" + DEPLOYMENT_SUFFIX)))
    found: dict[str, tuple[DeploymentBuilt, ...]] = {}
    for name in names:
        files = sorted((folder / name).glob("*" + DEPLOYMENT_SUFFIX)) if (folder / name).is_dir() else []
        if len(files) != 1:
            message = f"{'no' if not files else 'several'} {DEPLOYMENT_SUFFIX} of {name} in {folder / name}"
            hint = f"archive the deployment {name} in {work.variant} first"
            return _error(ReleaseWorkCode.DEPLOYMENT_MISSING, message, hint)
        read = deployment_from_data(json.loads(files[0].read_text(encoding="utf-8")))
        if read.value is None:
            return Result.failure(read.errors)
        found[name] = read.value[1]
    return Result.success(found)


def _not_named(work: RecordWork, record: Record) -> list[Diagnostic]:
    """A warning per deployment a build made and the recipe does not name. The project's own source may be in a folder
    of any name: a deployment of its is known by its name alone."""
    made = deployments_made(Path(work.deploy)) if work.deploy is not None else []
    return [
        Diagnostic.warning(
            ReleaseWorkCode.DEPLOYMENT_NOT_NAMED,
            f"{repo} makes the deployment {name}, which the recipe does not name: not in the release",
            hint=f'name it, .deployment("{name}"), or take it out of its CMakeLists.txt',
        )
        for repo, name in made
        if name not in record.deployments and Deployment(name, repo).named_in(work.project) not in record.deployments
    ]


def _made(folder: Path) -> list[str]:
    """The repositories with a package in ``folder``."""
    return sorted({p.parent.name for p in folder.glob("*/*" + PACKAGE_SUFFIX)})


def _list(changes: Sequence[str]) -> str:
    more = len(changes) - SHOWN_CHANGES
    return ", ".join(changes[:SHOWN_CHANGES]) + (f", {more} more" if more > 0 else "")


def _source(source: SourceFolder, git: Git) -> Result[tuple[Source, tuple[str, ...]]]:
    """What a record says of a source, and the paths changed in it."""
    folder = Path(source.folder)
    state = git.status(folder)
    if not isinstance(state, RepoState) or state.commit is None:
        why = state.describe() if isinstance(state, GitFailed) else "stopped" if isinstance(state, Stopped) else "none"
        return _error(ReleaseWorkCode.SOURCE, f"{source.repo}: the commit of {folder} is not known: {why}")
    ref = source.ref or state.branch or _tag(git, folder, state.commit) or state.commit
    remote = git.remote_url(folder)
    url = public_url(remote) if isinstance(remote, str) else None
    return Result.success((Source(ref, state.commit, state.dirty, url), state.changes))


def _tag(git: Git, folder: Path, commit: str) -> str | None:
    tags = git.tags_at(folder, commit)
    return tags[0] if isinstance(tags, tuple) and tags else None


# --- a release ---


def make_release(work: ReleaseWork, summary: Path | None = None) -> Result[Said]:
    """``summary``: a Markdown file what the release holds is added to (a job's summary on GitHub)."""
    expected, parts, out = work.expected, Path(work.parts), Path(work.out)
    records: list[Record] = []
    archives: dict[str, Path] = {}  # by name: where a variant's part has it
    for variant in expected.variants:
        file = parts / variant / record_file_name(expected.project, expected.version, variant)
        if not file.is_file():
            continue
        read = record_from_data(json.loads(file.read_text(encoding="utf-8")))
        if read.value is None:
            return Result.failure(Diagnostic.error(d.code, f"{file}: {d.message}", hint=d.hint) for d in read.errors)
        records.append(read.value)
        for repo, built in read.value.packages.items():
            archives.setdefault(built.archive, parts / variant / repo / built.archive)
        for name, deployed in read.value.deployments.items():
            archives |= {d.archive: parts / variant / DEPLOYMENTS / name / d.archive for d in deployed}
    if not records:
        message = f"no variant's part of {expected.project} {expected.version} in {parts}"
        return _error(ReleaseWorkCode.NO_PART, message, "make the record of a variant first")

    def sha256_of(archive: str) -> str | None:
        path = archives.get(archive)
        return file_sha256(path) if path is not None and path.is_file() else None

    merged = merge(expected, records, work.where, partial=work.where is Where.LOCAL, sha256_of=sha256_of)
    if merged.value is None:
        return Result.failure(merged.diagnostics)
    try:
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        for name, path in archives.items():
            shutil.copyfile(path, out / name)
        data = json.dumps(manifest_data(merged.value), indent=2) + "\n"
        (out / merged.value.file_name).write_text(data, encoding="utf-8")
    except OSError as e:
        return _error(ReleaseWorkCode.WRITE, f"cannot write the release in {out}: {e}")
    if summary is not None:
        add(summary, release_text(merged.value))
    partial = " (a partial release)" if merged.value.missing else ""
    return Result.success(
        (
            f"{out}: {merged.value.file_name}, {len(archives)} archives",
            f"{len(merged.value.variants)} of {len(expected.variants)} variants{partial}",
        ),
        merged.diagnostics,
    )
