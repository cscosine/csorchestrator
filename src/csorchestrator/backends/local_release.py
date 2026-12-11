"""The local handlers of the steps of a variant's part of a release (``domain.packaging``).

A package: its build's install folder (found in the plan, ``Step.installed``) as a tar.gz, the same bytes for the same
files (entries sorted, no times, owners or umask in it); its version from the CMake version file it installs
(``set(PACKAGE_VERSION "x")``, of the package named as the repository when there are several), unless the recipe
gives it (``Repo.publish(version=)``); its configurations,
each the build declares, installed (a ``*Targets-<configuration>.cmake``; a package with none, headers only: the
declared ones). Beside the archive, ``<archive's name>.csOrchestratorPackage``: what the record takes of it.

A record: the packages' ``.csOrchestratorPackage``, the sources (commit and local changes from ``git status``; the
ref the checkout asks, the project's own source its branch, else its tag, else its commit), how it was built.

A release: the parts in the workspace merged (``release.merge``: its checks; the variants not built a warning, a
partial release), then ``release/<project>-<version>`` made again whole: the manifest and the archives, flat.
"""

import gzip
import hashlib
import json
import os
import re
import shutil
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from csorchestrator.backends.local import LocalContext
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.configuration import Configuration, describe_configurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.packaging import PackageStep, RecordStep, ReleaseStep, SourceOf, release_folder
from csorchestrator.domain.plan import resolve_need
from csorchestrator.domain.release import (
    PACKAGE_SUFFIX,
    Built,
    PackageBuilt,
    Record,
    Source,
    Where,
    archive_name,
    expected_release,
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
from csorchestrator.domain.scope import PerVariant
from csorchestrator.domain.step import Step
from csorchestrator.foundation.git import Git, GitFailed, RepoState
from csorchestrator.foundation.process import Stopped
from csorchestrator.foundation.version import csorchestrator_version

VERSION_FILES = ("*ConfigVersion.cmake", "*-config-version.cmake")
_PACKAGE_VERSION = re.compile(r'^\s*set\(\s*PACKAGE_VERSION\s+"([^"]+)"\s*\)', re.MULTILINE)
_TARGETS = "targets-{}.cmake"
"""The end of the name of an exported targets file of one configuration (lower case, as CMake writes it)."""


class LocalReleaseCode(StrEnum):
    NOT_INSTALLED = "package.not-installed"
    VERSION = "package.version"
    CONFIGURATION = "package.configuration"
    WRITE = "package.write"
    PACKAGE_MISSING = "record.package-missing"
    SOURCE = "record.source"
    NO_PART = "release.no-part"


def _plan_steps(context: LocalContext) -> dict[Any, Step]:
    return {e.step.key: e.step for e in context.info.plan.entries}


def _error(step: Step, code: LocalReleaseCode, message: str, hint: str | None = None) -> Result[Any]:
    return Result.failure([Diagnostic.error(code, message, step=step.key, hint=hint)])


# --- a package ---


def run_package(step: PackageStep, context: LocalContext) -> Result[None]:
    steps = _plan_steps(context)
    found = resolve_need(step.build, step.scope, steps)
    installed = steps[found].installed() if found is not None else None
    folder = step.folder
    if installed is None or folder is None:  # validate_against says why
        return _error(step, LocalReleaseCode.NOT_INSTALLED, f"no install of {step.build!r} to package")
    install = context.info.workspace / installed.folder
    if not install.is_dir():
        return _error(
            step,
            LocalReleaseCode.NOT_INSTALLED,
            f"{step.repo} is not installed ({install})",
            hint=f"run the install of {step.build}",
        )
    given = step.package_version
    version = Result.success(given) if given is not None else package_version(install, step.repo)
    configurations = installed_configurations(install, installed.configurations)
    if version.value is None or configurations.value is None:
        return Result.failure(replace(d, step=step.key) for d in (*version.errors, *configurations.errors))
    out = context.info.workspace / folder
    name = archive_name(step.project, step.version, step.repo, version.value, step.part)
    try:
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        write_archive(install, out / name)
        sha256 = file_sha256(out / name)
        built = PackageBuilt(version.value, configurations.value, name, sha256)
        data = json.dumps(package_data(step.repo, built), indent=2) + "\n"
        (out / package_file_name(name)).write_text(data, encoding="utf-8")
    except OSError as e:
        return _error(step, LocalReleaseCode.WRITE, f"cannot write the package of {step.repo} in {out}: {e}")
    context.output(f"{name}: {step.repo} {version.value} ({describe_configurations(configurations.value)})")
    context.output(f"sha256 {sha256}")
    return Result.success(None)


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
    return Result.failure([Diagnostic.error(LocalReleaseCode.VERSION, problem, hint=hint)])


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
        return Result.failure([Diagnostic.error(LocalReleaseCode.CONFIGURATION, message)])
    return Result.success(tuple(declared))


def _entries(folder: Path) -> list[Path]:
    """Every file, folder and link under ``folder``, links to folders not followed, sorted by their relative path."""
    found: list[Path] = []
    for root, dirs, files in os.walk(folder):
        found += [Path(root) / name for name in (*dirs, *files)]
    return sorted(found, key=lambda p: p.relative_to(folder).as_posix())


def write_archive(folder: Path, archive: Path) -> None:
    """``folder``'s contents as a tar.gz, the same bytes for the same files: sorted, no times, no owners, modes
    0755 / 0644 (executable or not), gzip without a name or a time."""
    with (
        archive.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as zipped,
        tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as tar,
    ):
        for path in _entries(folder):
            info = tar.gettarinfo(str(path), arcname=path.relative_to(folder).as_posix())
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mode = 0o755 if info.isdir() or info.mode & 0o111 else 0o644
            if info.isfile():
                with path.open("rb") as content:
                    tar.addfile(info, content)
            else:
                tar.addfile(info)


def file_sha256(path: Path) -> str:
    with path.open("rb") as content:
        return hashlib.file_digest(content, "sha256").hexdigest()


# --- a record ---


def run_record(step: RecordStep, context: LocalContext) -> Result[None]:
    assert isinstance(step.scope, PerVariant)  # validate says so before any run
    variant = step.scope.variant
    folder = context.info.workspace / release_folder(variant)
    packages: dict[str, PackageBuilt] = {}
    for repo in step.packages:
        files = sorted((folder / repo).glob("*" + PACKAGE_SUFFIX)) if (folder / repo).is_dir() else []
        if len(files) != 1:
            return _error(
                step,
                LocalReleaseCode.PACKAGE_MISSING,
                f"{'no' if not files else 'several'} {PACKAGE_SUFFIX} of {repo} in {folder / repo}",
                hint=f"run package/{repo} in {variant.name}",
            )
        read = package_from_data(json.loads(files[0].read_text(encoding="utf-8")))
        if read.value is None:
            return Result.failure(replace(d, step=step.key) for d in read.errors)
        packages[repo] = read.value[1]
    steps = _plan_steps(context)
    git = Git(context.info.token)
    sources: dict[str, Source] = {}
    for source in step.sources:
        found = _source(source, step, steps, context, git)
        if found.value is None:
            return Result.failure(found.errors)
        sources[source.repo] = found.value
    cscmake = _checkout(step.cscmake, step, steps) if step.cscmake is not None else None
    built = Built(
        where=Where.LOCAL,
        when=datetime.now(UTC).isoformat(timespec="seconds"),
        csorchestrator=csorchestrator_version(),
        cscmake=cscmake.ref if cscmake is not None else None,
    )
    record = Record(step.project, step.version, variant.name, built, sources, packages)
    file = step.file
    assert file is not None
    try:
        (context.info.workspace / file).write_text(json.dumps(record_data(record), indent=2) + "\n", encoding="utf-8")
    except OSError as e:
        return _error(step, LocalReleaseCode.WRITE, f"cannot write {file}: {e}")
    changed = [name for name, s in sources.items() if s.changes]
    context.output(f"{file}: {len(packages)} packages, {len(sources)} sources")
    if changed:
        context.output("built with local changes: " + ", ".join(changed))
    return Result.success(None)


def _checkout(step_id: str, step: Step, steps: Mapping[Any, Step]) -> Checkout | None:
    found = resolve_need(step_id, step.scope, steps)
    checkout = steps[found] if found is not None else None
    return checkout if isinstance(checkout, Checkout) else None


def _source(
    source: SourceOf, step: RecordStep, steps: Mapping[Any, Step], context: LocalContext, git: Git
) -> Result[Source]:
    if source.checkout is None:
        folder, ref = context.info.project, None
    else:
        checkout = _checkout(source.checkout, step, steps)
        if checkout is None:
            return _error(step, LocalReleaseCode.SOURCE, f"{source.repo}: no checkout {source.checkout!r}")
        folder = checkout.local_path or context.info.workspace / checkout.folder
        ref = checkout.ref
    if folder is None:
        return _error(step, LocalReleaseCode.SOURCE, f"{source.repo}: no project folder")
    state = git.status(folder)
    if not isinstance(state, RepoState) or state.commit is None:
        why = state.describe() if isinstance(state, GitFailed) else "stopped" if isinstance(state, Stopped) else "none"
        return _error(step, LocalReleaseCode.SOURCE, f"{source.repo}: the commit of {folder} is not known: {why}")
    if ref is None:
        ref = state.branch or _tag(git, folder, state.commit) or state.commit
    return Result.success(Source(ref, state.commit, state.dirty))


def _tag(git: Git, folder: Path, commit: str) -> str | None:
    tags = git.tags_at(folder, commit)
    return tags[0] if isinstance(tags, tuple) and tags else None


# --- a release ---


def run_release(step: ReleaseStep, context: LocalContext) -> Result[None]:
    workspace = context.info.workspace
    expected = expected_release(step.project, step.version, step.published, step.variants, dict(step.providers))
    if expected.value is None:
        return Result.failure(replace(d, step=step.key) for d in expected.errors)
    records: list[Record] = []
    archives: dict[str, Path] = {}  # by name: where a variant's part has it
    for variant in step.variants:
        file = workspace / release_folder(variant) / record_file_name(step.project, step.version, variant.name)
        if not file.is_file():
            continue
        read = record_from_data(json.loads(file.read_text(encoding="utf-8")))
        if read.value is None:
            return Result.failure(replace(d, step=step.key, message=f"{file}: {d.message}") for d in read.errors)
        records.append(read.value)
        for repo, built in read.value.packages.items():
            archives.setdefault(built.archive, workspace / release_folder(variant) / repo / built.archive)
    if not records:
        return _error(
            step,
            LocalReleaseCode.NO_PART,
            f"no variant's part of {step.project} {step.version} in {workspace / 'release'}",
            hint="run the release-manifest step of a variant first",
        )

    def sha256_of(archive: str) -> str | None:
        path = archives.get(archive)
        return file_sha256(path) if path is not None and path.is_file() else None

    merged = merge(expected.value, records, Where.LOCAL, partial=True, sha256_of=sha256_of)
    diagnostics = tuple(replace(d, step=step.key) for d in merged.diagnostics)
    if merged.value is None:
        return Result.failure(diagnostics)
    out = workspace / step.folder
    try:
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        for name, path in archives.items():
            shutil.copyfile(path, out / name)
        data = json.dumps(manifest_data(merged.value), indent=2) + "\n"
        (out / merged.value.file_name).write_text(data, encoding="utf-8")
    except OSError as e:
        return _error(step, LocalReleaseCode.WRITE, f"cannot write the release in {out}: {e}")
    count = len(merged.value.variants)
    context.output(f"{out}: {merged.value.file_name}, {len(archives)} archives")
    partial = " (a partial release)" if merged.value.missing else ""
    context.output(f"{count} of {len(expected.value.variants)} variants{partial}")
    return Result.success(None, diagnostics)
