"""A release (plan S3): one manifest per release, made of one record per variant.

- ``Expected``: what the recipe says a release holds, known before anything is built: its packages (kind, the
  packages each is built against, of the release and of its providers: its consumers need them too), its providers
  (name, version) and its variants (each one's platform: what a consumer's variant is matched against).
- ``PackageBuilt``: one package as a variant's build made it (its version, configurations, archive, sha256), written
  beside its archive (``<archive's name>.csOrchestratorPackage``).
- ``DeploymentBuilt``: one deployment as a variant's build made it, an archive per configuration; beside them,
  ``.csOrchestratorDeployment``. In the release for who runs it: a consumer building against the release ignores it.
- ``Record``: what one variant's build made, its part of the release manifest
  (``<project>-<version>-<variant>.csOrchestratorManifestPart``): where, when and with what it was built, the sources
  (ref, commit, local changes) and its packages. Written by the variant's build (a file of the workspace locally, an
  artifact in CI), the same code in both.
- ``Manifest``: the release, ``<project>-<version>.csOrchestratorManifest``: the expected contents and the records,
  one section per variant. ``merge`` makes it from the records, only when every check passes; a variant built later
  (a board built locally) is merged into an existing manifest the same way.

Versions: a recipe says the final one (``1.2.0``), and so does everything a build makes. A release candidate
(``1.2.0-rc2``) and the final it becomes are the same files under another version (``stamped``); the final says the
candidate it was (``Manifest.promoted_from``).

Data only: the plain JSON data of a package, a record and a manifest (``*_data`` / ``*_from_data``; each names its
``schema``, the version of its format), no file read or written (the release stores). No reader of 0.1.x's
manifests: every library is released anew on 1.0.

A manifest made by a newer csorchestrator is read as far as it goes (``manifest_from_data``): a variant of a platform
not known here (a new Ubuntu) has no platform, so none of this recipe's is matched to it; a condition (``when``) on
such a platform holds for no build here. Both are named in ``Manifest.not_known``: what writes a manifest again refuses
it. A field not known is ignored, but in what a package needs of the system: an error, the need would be missing in
silence.
"""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum, StrEnum
from typing import Any, TypeVar

from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.package import Deployment, Package, Published
from csorchestrator.domain.platform import (
    Architecture,
    ArchitectureVariant,
    Compiler,
    CompilerVersion,
    Generator,
    Host,
    OsVersion,
    Platform,
)
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import Variant
from csorchestrator.domain.system import (
    On,
    OnField,
    SystemNeed,
    SystemSoftware,
    is_apt_name,
    scripts_data,
    scripts_from_data,
)

RELEASE_SCHEMA = "csorchestrator-release/1"
RECORD_SCHEMA = "csorchestrator-record/1"
PACKAGE_SCHEMA = "csorchestrator-package/1"
DEPLOYMENT_SCHEMA = "csorchestrator-deployment/1"
MANIFEST_SUFFIX = ".csOrchestratorManifest"
RECORD_SUFFIX = ".csOrchestratorManifestPart"
PACKAGE_SUFFIX = ".csOrchestratorPackage"
DEPLOYMENT_SUFFIX = ".csOrchestratorDeployment"
DEPLOYMENTS = "deployments"
"""The folder of a variant's deployments, in its part of the release."""
ARCHIVE_SUFFIX = ".tar.gz"
E = TypeVar("E", bound=Enum)


class ReleaseCode(StrEnum):
    UNPUBLISHED_DEPENDENCY = "release.unpublished-dependency"
    OTHER_RELEASE = "release.other-release"
    VARIANT_UNEXPECTED = "release.variant-unexpected"
    VARIANT_TWICE = "release.variant-twice"
    VARIANT_MISSING = "release.variant-missing"
    PACKAGE_MISSING = "release.package-missing"
    PACKAGE_UNEXPECTED = "release.package-unexpected"
    DEPLOYMENT_MISSING = "release.deployment-missing"
    DEPLOYMENT_UNEXPECTED = "release.deployment-unexpected"
    VERSION_DIFFERS = "release.version-differs"
    COMMIT_DIFFERS = "release.commit-differs"
    ARCHIVE_DIFFERS = "release.archive-differs"
    ARCHIVE_MISSING = "release.archive-missing"
    ARCHIVE_CHANGED = "release.archive-changed"
    LOCAL_CHANGES = "release.local-changes"
    SCHEMA = "release.schema"
    DATA = "release.data"


class Where(Enum):
    """Where a variant was built, and where a release is stored."""

    LOCAL = "local"
    GITHUB = "github"


@dataclass(frozen=True)
class PackageSpec:
    """A package as the recipe says it: its kind, the packages of the release it is built against and those of its
    providers, ``(provider, package)`` (its consumers need them too, and theirs: transitively), what it needs of the
    system (``Repo.system``; theirs too). Those for its own build or tests only are not here: no consumer needs
    them."""

    kind: Package
    depends: tuple[str, ...] = ()
    uses: tuple[tuple[str, str], ...] = ()
    system: tuple[SystemNeed, ...] = ()


@dataclass(frozen=True)
class Expected:
    """What a release holds, from the recipe: its packages and the variants they are built in. ``headers_from``: per
    system, the variant whose build makes its headers packages (one archive per system, not per variant: a
    multi-config build installs headers per configuration, a single-config one does not), the system's first.
    ``platforms``: each variant's (a variant that is only a name has none); ``providers``: the releases it is built
    against, by name, their version; ``deployments``: by name, the repository of each, made in every variant."""

    project: str
    version: str
    packages: Mapping[str, PackageSpec]
    variants: tuple[str, ...]
    headers_from: Mapping[str, str]
    platforms: Mapping[str, Platform]
    providers: Mapping[str, str]
    deployments: Mapping[str, str] = field(default_factory=dict)

    def makes(self, variant: str, package: str) -> bool:
        """Whether ``variant``'s build makes ``package``: a binaries package in every variant, a headers package in
        the one of its system."""
        spec = self.packages.get(package)
        if spec is None:
            return False
        return spec.kind is Package.BINARIES or variant in self.headers_from.values()


@dataclass(frozen=True)
class Built:
    """How a variant was built: where, when (ISO 8601, UTC), with which csorchestrator and csCMake (none: no csCMake
    build)."""

    where: Where
    when: str
    csorchestrator: str
    cscmake: str | None = None


@dataclass(frozen=True)
class Source:
    """A repository as built: the ref asked, the commit, whether it had local changes (a local build only), its address
    over the web (``None``: a local one, or a release made before it was recorded)."""

    ref: str
    commit: str
    changes: bool = False
    url: str | None = None


@dataclass(frozen=True)
class PackageBuilt:
    """A package as a variant's build made it: its version (its installed CMake version file), its configurations, its
    archive (the file's name in the release) and the archive's sha256."""

    version: str
    configurations: tuple[Configuration, ...]
    archive: str
    sha256: str


@dataclass(frozen=True)
class DeploymentBuilt:
    """A deployment as a variant's build made it, in one configuration: its archive (the file's name in the release)
    and the archive's sha256."""

    configuration: Configuration
    archive: str
    sha256: str


@dataclass(frozen=True)
class Record:
    """What one variant's build made, for the release ``project`` ``version``."""

    project: str
    version: str
    variant: str
    built: Built
    sources: Mapping[str, Source]
    packages: Mapping[str, PackageBuilt]
    deployments: Mapping[str, tuple[DeploymentBuilt, ...]] = field(default_factory=dict)

    @property
    def file_name(self) -> str:
        return record_file_name(self.project, self.version, self.variant)

    @property
    def archives(self) -> tuple[tuple[str, str], ...]:
        """Every archive it names, with its sha256."""
        packages = [(p.archive, p.sha256) for p in self.packages.values()]
        return (*packages, *((d.archive, d.sha256) for built in self.deployments.values() for d in built))


@dataclass(frozen=True)
class Manifest:
    """A release: where it is stored, what the recipe expects, and the record of each variant built (by its id, in the
    order of ``expected.variants``). ``promoted_from``: of a final, the version of the candidate it was. ``not_known``:
    what of it, read from a file, this csorchestrator does not know and left out."""

    store: Where
    expected: Expected
    variants: Mapping[str, Record]
    promoted_from: str | None = None
    not_known: tuple[str, ...] = ()

    @property
    def project(self) -> str:
        return self.expected.project

    @property
    def version(self) -> str:
        return self.expected.version

    @property
    def file_name(self) -> str:
        return manifest_file_name(self.project, self.version)

    @property
    def missing(self) -> tuple[str, ...]:
        """The expected variants without a record (a partial release)."""
        return tuple(v for v in self.expected.variants if v not in self.variants)


_BEFORE_FINAL = ("rc", "alpha", "beta", "preview", "dev", "test")
_CANDIDATE = re.compile(r"(?P<final>.+)-rc(?P<number>[1-9][0-9]*)")


@dataclass(frozen=True, order=True)
class Candidate:
    """A release candidate: the ``number``-th of the version ``final``."""

    final: str
    number: int

    @property
    def version(self) -> str:
        return f"{self.final}-rc{self.number}"


def candidate_of(version: str) -> Candidate | None:
    """The candidate ``version`` is (``1.2.0-rc2``); ``None``: it is not one."""
    found = _CANDIDATE.fullmatch(version)
    return Candidate(found["final"], int(found["number"])) if found is not None else None


def release_tag(version: str) -> str:
    """The tag of the release ``version``, in the project's repository: what its GitHub release is of."""
    return f"v{version}"


def is_prerelease(version: str) -> bool:
    """Whether ``version`` comes before a final one: ``1.2.0-rc1``, ``1.2.0-test``; not ``6.12.0-cs.1``, a build level
    of one's own."""
    return any(part.startswith(_BEFORE_FINAL) for part in version.split("-")[1:])


def manifest_file_name(project: str, version: str) -> str:
    return f"{project}-{version}{MANIFEST_SUFFIX}"


def record_file_name(project: str, version: str, variant: str) -> str:
    return f"{project}-{version}-{variant}{RECORD_SUFFIX}"


def system_of(variant: Variant) -> str:
    """The system a headers archive is made for: the variant's host system (a variant that is only a name: its
    own)."""
    return variant.platform.host.value if variant.platform is not None else variant.name


def archive_name(project: str, version: str, package: str, package_version: str, part: str) -> str:
    """A package's archive in a release: ``<project>-<version>-<package>-<its version>-<part>.tar.gz``, ``part`` its
    variant (binaries) or its system (headers)."""
    return f"{project}-{version}-{package}-{package_version}-{part}{ARCHIVE_SUFFIX}"


def package_file_name(archive: str) -> str:
    """The file of a package beside its archive: the archive's name, ``.csOrchestratorPackage`` for ``.tar.gz``."""
    return archive.removesuffix(ARCHIVE_SUFFIX) + PACKAGE_SUFFIX


def deployment_stem(deployment: Deployment, project: str, version: str) -> str:
    """The start of the names of a deployment's files: ``<project>-<version>-<name>``, its repository before the name
    when it is not the project itself."""
    name = deployment.name if deployment.repo == project else f"{deployment.repo}-{deployment.name}"
    return f"{project}-{version}-{name}"


def expected_release(
    project: str,
    version: str,
    published: Sequence[Published],
    variants: Sequence[Variant],
    providers: Mapping[str, str],
    deployments: Sequence[Deployment] = (),
) -> Result[Expected]:
    """The expected contents of a release of the recipe's ``published`` repositories and ``deployments``, built in
    ``variants`` against ``providers`` (name: version). A published repository built
    against one not published is an error: its consumers would not find it."""
    names = {p.repo for p in published}
    errors = [
        Diagnostic.error(
            ReleaseCode.UNPUBLISHED_DEPENDENCY,
            f"{p.repo} is published and depends on {d}, which is not: its consumers would not find it",
            hint=f"publish {d} too (Repo.publish)",
        )
        for p in published
        for d in p.depends
        if d not in names
    ]
    if errors:
        return Result.failure(errors)
    packages = {p.repo: PackageSpec(p.package, p.depends, p.uses, p.system) for p in published}
    headers_from: dict[str, str] = {}
    for variant in variants:
        headers_from.setdefault(system_of(variant), variant.name)
    in_order = tuple(dict.fromkeys(v.name for v in variants))
    platforms = {v.name: v.platform for v in variants if v.platform is not None}
    deployed = {d.name: d.repo for d in deployments}
    return Result.success(
        Expected(project, version, packages, in_order, headers_from, platforms, dict(providers), deployed)
    )


def merge(
    expected: Expected,
    records: Iterable[Record],
    store: Where,
    *,
    previous: Manifest | None = None,
    partial: bool = False,
    sha256_of: Callable[[str], str | None] | None = None,
) -> Result[Manifest]:
    """The manifest of ``records`` (and of ``previous``'s, a record of a variant replacing its own), when every check
    passes: each record of this release and of an expected variant, once; every expected variant there (``partial``:
    the missing ones a warning); every package and deployment of the recipe in every variant, and only those; a
    package of one version and its repository of one commit across the variants; an archive of a headers package (one
    per system, named by several variants) the same file; no local changes in a release stored on GitHub; each archive
    present and unchanged (``sha256_of``: the sha256 of a release's file, ``None`` when missing; not given: not
    checked)."""
    problems: list[Diagnostic] = []
    by_variant: dict[str, Record] = dict(previous.variants) if previous is not None else {}
    seen: set[str] = set()
    for record in records:
        if (record.project, record.version) != (expected.project, expected.version):
            problems.append(
                Diagnostic.error(
                    ReleaseCode.OTHER_RELEASE,
                    f"the record of {record.variant} is of {record.project} {record.version}, not of"
                    f" {expected.project} {expected.version}",
                )
            )
        elif record.variant not in expected.variants:
            problems.append(
                Diagnostic.error(
                    ReleaseCode.VARIANT_UNEXPECTED,
                    f"a record of {record.variant}, not a variant of the recipe",
                    hint="the recipe's variants: " + ", ".join(expected.variants),
                )
            )
        elif record.variant in seen:
            problems.append(Diagnostic.error(ReleaseCode.VARIANT_TWICE, f"two records of {record.variant}"))
        else:
            seen.add(record.variant)
            by_variant[record.variant] = record
    ordered = {v: by_variant[v] for v in expected.variants if v in by_variant}
    problems += _missing(expected, ordered, partial)
    problems += _packages(expected, ordered)
    problems += _deployments(expected, ordered)
    problems += _one_version(ordered)
    problems += _one_commit(ordered)
    problems += _one_archive(ordered)
    if store is Where.GITHUB:
        problems += _no_local_changes(ordered)
    if sha256_of is not None:
        problems += _archives(ordered, sha256_of)
    manifest = Manifest(store, expected, ordered)
    if any(p.level is Level.ERROR for p in problems):
        return Result.failure(problems)
    return Result.success(manifest, problems)


@dataclass(frozen=True)
class Stamped:
    """A release under another version: its manifest, and the new name of each archive, by its old one."""

    manifest: Manifest
    archives: Mapping[str, str]


def stamped(
    manifest: Manifest, version: str, providers: Mapping[str, str] | None = None, promoted_from: str | None = None
) -> Stamped:
    """The same release as ``version``: the same archives under its name, the rest of the manifest as it is but the
    versions of ``providers`` (those that changed theirs too)."""
    old, new = f"{manifest.project}-{manifest.version}-", f"{manifest.project}-{version}-"

    def renamed(archive: str) -> str:
        return new + archive.removeprefix(old)

    variants = {
        variant: replace(
            record,
            version=version,
            packages={n: replace(p, archive=renamed(p.archive)) for n, p in record.packages.items()},
            deployments={
                n: tuple(replace(d, archive=renamed(d.archive)) for d in built)
                for n, built in record.deployments.items()
            },
        )
        for variant, record in manifest.variants.items()
    }
    expected = replace(
        manifest.expected, version=version, providers={**manifest.expected.providers, **(providers or {})}
    )
    archives = {name: renamed(name) for r in manifest.variants.values() for name, _ in r.archives}
    return Stamped(Manifest(manifest.store, expected, variants, promoted_from), archives)


def _missing(expected: Expected, records: Mapping[str, Record], partial: bool) -> list[Diagnostic]:
    missing = [v for v in expected.variants if v not in records]
    if not missing:
        return []
    message = f"no record of {len(missing)} of the {len(expected.variants)} variants: " + ", ".join(missing)
    if partial:
        return [Diagnostic.warning(ReleaseCode.VARIANT_MISSING, f"a partial release: {message}")]
    hint = "build them, or release without them on purpose (a partial release)"
    return [Diagnostic.error(ReleaseCode.VARIANT_MISSING, message, hint=hint)]


def _packages(expected: Expected, records: Mapping[str, Record]) -> list[Diagnostic]:
    problems: list[Diagnostic] = []
    for variant, record in records.items():
        problems += [
            Diagnostic.error(ReleaseCode.PACKAGE_MISSING, f"{variant}: no package {name}")
            for name in expected.packages
            if expected.makes(variant, name) and name not in record.packages
        ]
        problems += [
            Diagnostic.error(ReleaseCode.PACKAGE_UNEXPECTED, f"{variant}: a package {name}, not one this variant makes")
            for name in record.packages
            if not expected.makes(variant, name)
        ]
    return problems


def _deployments(expected: Expected, records: Mapping[str, Record]) -> list[Diagnostic]:
    problems: list[Diagnostic] = []
    for variant, record in records.items():
        problems += [
            Diagnostic.error(ReleaseCode.DEPLOYMENT_MISSING, f"{variant}: no deployment {name} of {repo}")
            for name, repo in expected.deployments.items()
            if not record.deployments.get(name)
        ]
        problems += [
            Diagnostic.error(ReleaseCode.DEPLOYMENT_UNEXPECTED, f"{variant}: a deployment {name}, not the recipe's")
            for name in record.deployments
            if name not in expected.deployments
        ]
    return problems


def _one_version(records: Mapping[str, Record]) -> list[Diagnostic]:
    versions: dict[str, dict[str, list[str]]] = {}  # package -> version -> variants
    for variant, record in records.items():
        for name, built in record.packages.items():
            versions.setdefault(name, {}).setdefault(built.version, []).append(variant)
    return [
        Diagnostic.error(
            ReleaseCode.VERSION_DIFFERS,
            f"{name} is of several versions: " + "; ".join(f"{v} in {', '.join(vs)}" for v, vs in found.items()),
            hint="a package has one version in a release: the same sources in every variant",
        )
        for name, found in versions.items()
        if len(found) > 1
    ]


def _one_commit(records: Mapping[str, Record]) -> list[Diagnostic]:
    commits: dict[str, dict[str, list[str]]] = {}  # repository -> commit -> variants
    for variant, record in records.items():
        for name, source in record.sources.items():
            commits.setdefault(name, {}).setdefault(source.commit, []).append(variant)
    return [
        Diagnostic.error(
            ReleaseCode.COMMIT_DIFFERS,
            f"{name} was built from several commits: "
            + "; ".join(f"{c[:12]} in {', '.join(vs)}" for c, vs in found.items()),
            hint="its ref moved while the variants were built: build them again from one commit (a tag)",
        )
        for name, found in commits.items()
        if len(found) > 1
    ]


def _one_archive(records: Mapping[str, Record]) -> list[Diagnostic]:
    """An archive named by several variants (a headers package's, one per system) is one file: one sha256."""
    sums: dict[str, set[str]] = {}
    for record in records.values():
        for archive, sha256 in record.archives:
            sums.setdefault(archive, set()).add(sha256)
    return [
        Diagnostic.error(ReleaseCode.ARCHIVE_DIFFERS, f"{archive}: several variants made it, with different contents")
        for archive, found in sums.items()
        if len(found) > 1
    ]


def _no_local_changes(records: Mapping[str, Record]) -> list[Diagnostic]:
    return [
        Diagnostic.error(
            ReleaseCode.LOCAL_CHANGES,
            f"{variant}: {name} was built with local changes, not in a release on GitHub",
            hint="the variant's release-manifest step names them: commit them, or files its build writes in the source",
        )
        for variant, record in records.items()
        for name, source in record.sources.items()
        if source.changes
    ]


def _archives(records: Mapping[str, Record], sha256_of: Callable[[str], str | None]) -> list[Diagnostic]:
    problems: list[Diagnostic] = []
    checked: set[str] = set()
    for record in records.values():
        for archive, sha256 in record.archives:
            if archive in checked:
                continue
            checked.add(archive)
            found = sha256_of(archive)
            if found is None:
                problems.append(Diagnostic.error(ReleaseCode.ARCHIVE_MISSING, f"{archive}: not in the release"))
            elif found != sha256:
                problems.append(
                    Diagnostic.error(ReleaseCode.ARCHIVE_CHANGED, f"{archive}: its sha256 is not the one of its record")
                )
    return problems


# --- the plain JSON data ---


def package_data(repo: str, built: PackageBuilt) -> dict[str, Any]:
    return {"schema": PACKAGE_SCHEMA, "repo": repo, **_package_part(built)}


def package_from_data(data: object) -> Result[tuple[str, PackageBuilt]]:
    """A package (its repository's name, what was built) from its plain JSON data; a wrong schema, a missing or wrong
    field: a diagnostic."""
    try:
        found = _mapping(data, "the package")
        _schema(found, PACKAGE_SCHEMA)
        return Result.success((_text(found, "repo"), _package_built(found)))
    except _FormatError as bad:
        return _refused(bad)


def deployment_data(name: str, built: Sequence[DeploymentBuilt]) -> dict[str, Any]:
    return {"schema": DEPLOYMENT_SCHEMA, "name": name, "configurations": _deployment_part(built)}


def deployment_from_data(data: object) -> Result[tuple[str, tuple[DeploymentBuilt, ...]]]:
    """A deployment (its name, what was built) from its plain JSON data; a wrong schema, a missing or wrong field: a
    diagnostic."""
    try:
        found = _mapping(data, "the deployment")
        _schema(found, DEPLOYMENT_SCHEMA)
        return Result.success((_text(found, "name"), _deployment_built(_mappings(found, "configurations"))))
    except _FormatError as bad:
        return _refused(bad)


def record_data(record: Record) -> dict[str, Any]:
    return {"schema": RECORD_SCHEMA, **_identity(record), **_variant_part(record)}


def expected_data(expected: Expected) -> dict[str, Any]:
    return {
        "project": expected.project,
        "version": expected.version,
        "providers": dict(expected.providers),
        "packages": {
            name: {
                "kind": spec.kind.value,
                "depends": list(spec.depends),
                "uses": [{"provider": provider, "package": package} for provider, package in spec.uses],
                **({"system": [_need_data(n) for n in spec.system]} if spec.system else {}),
            }
            for name, spec in expected.packages.items()
        },
        "expected_variants": list(expected.variants),
        "platforms": {variant: platform_data(platform) for variant, platform in expected.platforms.items()},
        "headers_from": dict(expected.headers_from),
        **({"deployments": dict(expected.deployments)} if expected.deployments else {}),
    }


def _need_data(need: SystemNeed) -> dict[str, Any]:
    when = {field.value: [v.value for v in values] for field, values in need.when.values().items()}
    return {
        **({"apt": list(need.apt)} if need.apt or not need.software else {}),
        **({"software": [_software_data(s) for s in need.software]} if need.software else {}),
        **({"when": when} if when else {}),
    }


def _software_data(software: SystemSoftware) -> dict[str, Any]:
    on = {host.value: scripts_data(scripts) for host in Host if (scripts := software.on(host)) is not None}
    return {"name": software.name, "version": software.version, "scripts": on}


def manifest_data(manifest: Manifest) -> dict[str, Any]:
    return {
        "schema": RELEASE_SCHEMA,
        "store": manifest.store.value,
        **({"promoted_from": manifest.promoted_from} if manifest.promoted_from is not None else {}),
        **expected_data(manifest.expected),
        "variants": {variant: _variant_part(record) for variant, record in manifest.variants.items()},
    }


def platform_data(platform: Platform) -> dict[str, str]:
    return {
        "host": platform.host.value,
        "os_version": platform.os_version.value,
        "architecture": platform.architecture.value,
        "architecture_variant": platform.architecture_variant.value,
        "compiler": platform.compiler.value,
        "compiler_version": platform.compiler_version.value,
        "generator": platform.generator.value,
    }


def platform_from_data(data: object) -> Result[Platform]:
    """A platform from its plain JSON data; a missing or wrong field: a diagnostic."""
    try:
        return Result.success(_platform_from(_mapping(data, "the platform")))
    except _FormatError as bad:
        return _refused(bad)


def _platform_from(data: Mapping[str, Any]) -> Platform:
    return Platform(
        host=_enum(Host, _text(data, "host")),
        os_version=_enum(OsVersion, _text(data, "os_version")),
        architecture=_enum(Architecture, _text(data, "architecture")),
        architecture_variant=_enum(ArchitectureVariant, _text(data, "architecture_variant")),
        compiler=_enum(Compiler, _text(data, "compiler")),
        compiler_version=_enum(CompilerVersion, _text(data, "compiler_version")),
        generator=_enum(Generator, _text(data, "generator")),
    )


def _identity(record: Record) -> dict[str, Any]:
    return {"project": record.project, "version": record.version, "variant": record.variant}


def _variant_part(record: Record) -> dict[str, Any]:
    built = record.built
    deployed = {name: _deployment_part(d) for name, d in record.deployments.items()}
    return {
        "built": {
            "where": built.where.value,
            "when": built.when,
            "csorchestrator": built.csorchestrator,
            "cscmake": built.cscmake,
        },
        "sources": {
            name: {
                "ref": s.ref,
                "commit": s.commit,
                "changes": s.changes,
                **({"url": s.url} if s.url is not None else {}),
            }
            for name, s in record.sources.items()
        },
        "packages": {name: _package_part(p) for name, p in record.packages.items()},
        **({"deployments": deployed} if deployed else {}),
    }


def _package_part(built: PackageBuilt) -> dict[str, Any]:
    return {
        "version": built.version,
        "configurations": [c.name for c in built.configurations],
        "archive": built.archive,
        "sha256": built.sha256,
    }


def _deployment_part(built: Sequence[DeploymentBuilt]) -> dict[str, Any]:
    return {d.configuration.name: {"archive": d.archive, "sha256": d.sha256} for d in built}


class _FormatError(Exception):
    """Data not of the format (caught here, a diagnostic outside)."""


def record_from_data(data: object) -> Result[Record]:
    """A record from its plain JSON data; a wrong schema, a missing or wrong field: a diagnostic."""
    try:
        found = _mapping(data, "the record")
        _schema(found, RECORD_SCHEMA)
        identity = (_text(found, "project"), _text(found, "version"), _text(found, "variant"))
        return Result.success(_record_part(found, *identity))
    except _FormatError as bad:
        return _refused(bad)


def expected_from_data(data: object) -> Result[Expected]:
    """The expected contents from their plain JSON data; a missing or wrong field: a diagnostic."""
    try:
        return Result.success(_expected_part(_mapping(data, "the expected release")))
    except _FormatError as bad:
        return _refused(bad)


def manifest_from_data(data: object) -> Result[Manifest]:
    """A manifest from its plain JSON data, a newer csorchestrator's too (``Manifest.not_known``); a wrong schema, a
    missing or wrong field: a diagnostic."""
    try:
        found = _mapping(data, "the manifest")
        _schema(found, RELEASE_SCHEMA)
        found, not_known = _known(found)
        expected = _expected_part(found)
        variants = {
            variant: _record_part(part, expected.project, expected.version, variant)
            for variant, part in _mappings(found, "variants").items()
        }
        promoted_from = _text(found, "promoted_from") if "promoted_from" in found else None
        store = _enum(Where, _text(found, "store"))
        return Result.success(Manifest(store, expected, variants, promoted_from, not_known))
    except _FormatError as bad:
        return _refused(bad)


_PLATFORM_FIELDS: Mapping[str, type[Enum]] = {
    "host": Host,
    "os_version": OsVersion,
    "architecture": Architecture,
    "architecture_variant": ArchitectureVariant,
    "compiler": Compiler,
    "compiler_version": CompilerVersion,
    "generator": Generator,
}


def _is_new(field: str, value: object) -> bool:
    """A value of a platform's ``field`` that a newer csorchestrator has and this one has not (one that is not a text is
    wrong, not new)."""
    return isinstance(value, str) and value not in {member.value for member in _PLATFORM_FIELDS[field]}


def _known(data: Mapping[str, Any]) -> tuple[dict[str, Any], tuple[str, ...]]:
    """A manifest's data without the platforms not known here, and what was left out: the platform of a variant (its
    record stays: the headers its system's variants share may be its), the values of a condition, a need whose condition
    has none left, a software's scripts of another system."""
    left_out: list[str] = []
    platforms = {}
    for variant, platform in _mappings(data, "platforms").items():
        new = [str(platform[f]) for f in _PLATFORM_FIELDS if _is_new(f, platform.get(f))]
        if new:
            left_out.append(f"{variant} ({', '.join(new)})")
        else:
            platforms[variant] = platform
    packages: dict[str, Any] = {}
    for name, spec in _mappings(data, "packages").items():
        needs = spec.get("system")
        if isinstance(needs, list):
            known = [_known_need(_mapping(n, "a system need"), name, left_out) for n in needs]
            spec = {**spec, "system": [n for n in known if n is not None]}
        packages[name] = spec
    return {**data, "platforms": platforms, "packages": packages}, tuple(left_out)


def _known_need(need: Mapping[str, Any], package: str, left_out: list[str]) -> Mapping[str, Any] | None:
    """``need`` with what is known here; ``None``: it is for no build here."""
    when = dict(_mapping(need.get("when", {}), "when"))
    for key, values in when.items():
        if key not in _PLATFORM_FIELDS or not isinstance(values, list):
            continue  # an error when it is read
        new = [v for v in values if _is_new(key, v)]
        if new:
            left_out.append(f"what {package} needs on {', '.join(new)}")
            when[key] = [v for v in values if v not in new]
            if not when[key]:
                return None
    known = {**need, **({"when": when} if when else {})}
    software = need.get("software")
    if isinstance(software, list):
        kept = []
        for one in (_mapping(s, "a software") for s in software):
            scripts = _mappings(one, "scripts")
            new = [host for host in scripts if _is_new("host", host)]
            if new:
                left_out.append(f"what {package} needs on {', '.join(new)}")
            if len(new) < len(scripts) or not scripts:
                kept.append({**one, "scripts": {h: s for h, s in scripts.items() if h not in new}})
        if not kept and software and not need.get("apt"):
            return None
        known["software"] = kept
    return known


def _expected_part(data: Mapping[str, Any]) -> Expected:
    packages = {
        name: PackageSpec(
            _enum(Package, _text(spec, "kind")), _texts(spec, "depends"), _uses(spec), _system(name, spec)
        )
        for name, spec in _mappings(data, "packages").items()
    }
    return Expected(
        _text(data, "project"),
        _text(data, "version"),
        packages,
        _texts(data, "expected_variants"),
        _texts_by_name(data, "headers_from"),
        {variant: _platform_from(p) for variant, p in _mappings(data, "platforms").items()},
        _texts_by_name(data, "providers"),
        _texts_by_name(data, "deployments") if "deployments" in data else {},
    )


def _record_part(data: Mapping[str, Any], project: str, version: str, variant: str) -> Record:
    built = _mapping(data.get("built"), f"{variant}: built")
    cscmake = built.get("cscmake")
    if cscmake is not None and not isinstance(cscmake, str):
        raise _FormatError(f"{variant}: built: cscmake is not a text")
    return Record(
        project=project,
        version=version,
        variant=variant,
        built=Built(
            where=_enum(Where, _text(built, "where")),
            when=_text(built, "when"),
            csorchestrator=_text(built, "csorchestrator"),
            cscmake=cscmake,
        ),
        sources={
            name: Source(
                _text(s, "ref"), _text(s, "commit"), _flag(s, "changes"), _text(s, "url") if "url" in s else None
            )
            for name, s in _mappings(data, "sources").items()
        },
        packages={name: _package_built(p) for name, p in _mappings(data, "packages").items()},
        deployments={
            name: _deployment_built(_mappings(deployments, name))
            for deployments in (_mappings(data, "deployments") if "deployments" in data else {},)
            for name in deployments
        },
    )


def _package_built(data: Mapping[str, Any]) -> PackageBuilt:
    return PackageBuilt(
        version=_text(data, "version"),
        configurations=tuple(Configuration(c) for c in _texts(data, "configurations")),
        archive=_text(data, "archive"),
        sha256=_text(data, "sha256"),
    )


def _deployment_built(data: Mapping[str, Mapping[str, Any]]) -> tuple[DeploymentBuilt, ...]:
    return tuple(DeploymentBuilt(Configuration(c), _text(d, "archive"), _text(d, "sha256")) for c, d in data.items())


def _refused(bad: _FormatError) -> Result[Any]:
    code = ReleaseCode.SCHEMA if bad.args[0].startswith("schema") else ReleaseCode.DATA
    return Result.failure([Diagnostic.error(code, str(bad.args[0]))])


def _schema(data: Mapping[str, Any], schema: str) -> None:
    found = data.get("schema")
    if found != schema:
        raise _FormatError(f"schema {found!r}, not {schema!r}: not a csorchestrator 1.0 file (or of a newer one)")


def _mapping(value: object, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _FormatError(f"{what} is not a JSON object")
    return value


def _mappings(data: Mapping[str, Any], key: str) -> dict[str, Mapping[str, Any]]:
    value = _mapping(data.get(key), key)
    return {str(k): _mapping(v, f"{key}.{k}") for k, v in value.items()}


def _text(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise _FormatError(f"{key} is missing or not a text")
    return value


def _texts(data: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = data.get(key)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise _FormatError(f"{key} is missing or not a list of texts")
    return tuple(value)


def _texts_by_name(data: Mapping[str, Any], key: str) -> dict[str, str]:
    value = _mapping(data.get(key), key)
    return {str(k): _text(value, k) for k in value}


def _uses(data: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    value = data.get("uses")
    if not isinstance(value, list):
        raise _FormatError("uses is missing or not a list")
    found = [_mapping(u, "a use") for u in value]
    return tuple((_text(u, "provider"), _text(u, "package")) for u in found)


_NEED_FIELDS = frozenset({"apt", "software", "when"})


def _system(package: str, data: Mapping[str, Any]) -> tuple[SystemNeed, ...]:
    """What ``package`` needs of the system; none: not said. A kind of need not known is refused, not ignored: it would
    be missing, and nothing would say it."""
    value = data.get("system", [])
    if not isinstance(value, list):
        raise _FormatError("system is not a list")
    needs = []
    for need in (_mapping(n, "a system need") for n in value):
        unknown = [field for field in need if field not in _NEED_FIELDS]
        if unknown:
            raise _FormatError(
                f"system: {package} needs something this csorchestrator does not know, {unknown[0]!r} (a newer one made"
                " this release): update csorchestrator"
            )
        software = need.get("software", [])
        if not isinstance(software, list):
            raise _FormatError("system: software is not a list")
        apt = _texts(need, "apt") if "apt" in need or not software else ()
        wrong = next((name for name in apt if not is_apt_name(name)), None)
        if wrong is not None:
            raise _FormatError(f"system: {wrong!r} is not a name of an apt package")
        when = _on(_mapping(need.get("when", {}), "when"))
        needs.append(SystemNeed(apt, when, tuple(_software(_mapping(s, "a software")) for s in software)))
    return tuple(needs)


def _software(data: Mapping[str, Any]) -> SystemSoftware:
    found = {}
    for host, scripts in _mappings(data, "scripts").items():
        read = scripts_from_data(scripts)
        if read is None:
            raise _FormatError(f"system: scripts.{host}: not a check and an install, each a list of lines")
        found[_enum(Host, host)] = read
    software = SystemSoftware(
        _text(data, "name"),
        _text(data, "version"),
        linux=found.get(Host.LINUX),
        windows=found.get(Host.WINDOWS),
        macos=found.get(Host.MACOS),
    )
    problem = software.problem()
    if problem is not None:
        raise _FormatError(f"system: {problem}")
    return software


def _on(when: Mapping[str, Any]) -> On:
    """A condition; a field this csorchestrator does not know is refused, not ignored: the need would be everyone's."""
    unknown = [field for field in when if field not in set(OnField)]
    if unknown:
        raise _FormatError(f"system: when: {unknown[0]!r} is not known (a newer csorchestrator made this release)")

    def values(field: OnField, kind: type[E]) -> tuple[E, ...]:
        return tuple(_enum(kind, v) for v in _texts(when, field)) if field in when else ()

    return On(
        values(OnField.OS_VERSION, OsVersion),
        values(OnField.ARCHITECTURE, Architecture),
        values(OnField.ARCHITECTURE_VARIANT, ArchitectureVariant),
        values(OnField.COMPILER, Compiler),
    )


def _flag(data: Mapping[str, Any], key: str) -> bool:
    value = data.get(key)
    if not isinstance(value, bool):
        raise _FormatError(f"{key} is missing or not true / false")
    return value


def _enum(kind: type[E], value: str) -> E:
    try:
        return kind(value)
    except ValueError:
        raise _FormatError(f"{value!r} is not one of {', '.join(str(m.value) for m in kind)}") from None
