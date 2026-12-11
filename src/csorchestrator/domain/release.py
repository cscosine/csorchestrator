"""A release (plan S3): one manifest per release, made of one record per variant.

- ``Expected``: what the recipe says a release holds, known before anything is built: its packages (kind, the
  packages each depends on, for building and for its tests only) and its variants.
- ``Record``: what one variant's build made: where, when and with what it was built, the sources (ref, commit, local
  changes) and per package its version, configurations, archive and sha256. Written by the variant's build (a file
  of the workspace locally, an artifact in CI), the same code in both.
- ``Manifest``: the release, ``<project>-<version>.csOrchestratorManifest``: the expected contents and the records,
  one section per variant. ``merge`` makes it from the records, only when every check passes; a variant built later
  (a board built locally) is merged into an existing manifest the same way.

Data only: the plain JSON data of a record and of a manifest (``*_data`` / ``*_from_data``), no file read or written
(the release stores). No reader of 0.1.x's manifests: every library is released anew on 1.0.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import Any, TypeVar

from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.package import Package, Published
from csorchestrator.domain.result import Result

RELEASE_SCHEMA = "csorchestrator-release/1"
RECORD_SCHEMA = "csorchestrator-record/1"
MANIFEST_SUFFIX = ".csOrchestratorManifest"
RECORD_SUFFIX = ".record.json"
E = TypeVar("E", bound=Enum)


class ReleaseCode(StrEnum):
    UNPUBLISHED_DEPENDENCY = "release.unpublished-dependency"
    OTHER_RELEASE = "release.other-release"
    VARIANT_UNEXPECTED = "release.variant-unexpected"
    VARIANT_TWICE = "release.variant-twice"
    VARIANT_MISSING = "release.variant-missing"
    PACKAGE_MISSING = "release.package-missing"
    PACKAGE_UNEXPECTED = "release.package-unexpected"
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
    """A package as the recipe says it: its kind, the packages of the release it needs (to be built against, and only
    for its tests)."""

    kind: Package
    depends: tuple[str, ...] = ()
    test_depends: tuple[str, ...] = ()


@dataclass(frozen=True)
class Expected:
    """What a release holds, from the recipe: its packages and the variants they are built in."""

    project: str
    version: str
    packages: Mapping[str, PackageSpec]
    variants: tuple[str, ...]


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
    """A repository as built: the ref asked, the commit, whether it had local changes (a local build only)."""

    ref: str
    commit: str
    changes: bool = False


@dataclass(frozen=True)
class PackageBuilt:
    """A package as a variant's build made it: its version (its installed CMake version file), its configurations, its
    archive (the file's name in the release) and the archive's sha256."""

    version: str
    configurations: tuple[Configuration, ...]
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

    @property
    def file_name(self) -> str:
        return f"{self.project}-{self.version}-{self.variant}{RECORD_SUFFIX}"


@dataclass(frozen=True)
class Manifest:
    """A release: where it is stored, what the recipe expects, and the record of each variant built (by its id, in the
    order of ``expected.variants``)."""

    store: Where
    expected: Expected
    variants: Mapping[str, Record]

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


def manifest_file_name(project: str, version: str) -> str:
    return f"{project}-{version}{MANIFEST_SUFFIX}"


def expected_release(
    project: str, version: str, published: Sequence[Published], variants: Sequence[str]
) -> Result[Expected]:
    """The expected contents of a release of the recipe's ``published`` repositories, built in ``variants``. A
    published repository depending on one not published is an error (for its tests too: a consumer building it
    again would not find it)."""
    names = {p.repo for p in published}
    errors = [
        Diagnostic.error(
            ReleaseCode.UNPUBLISHED_DEPENDENCY,
            f"{p.repo} is published and depends on {d}, which is not: its consumers would not find it",
            hint=f"publish {d} too (Repo.publish)",
        )
        for p in published
        for d in (*p.depends, *p.test_depends)
        if d not in names
    ]
    if errors:
        return Result.failure(errors)
    packages = {p.repo: PackageSpec(p.package, p.depends, p.test_depends) for p in published}
    return Result.success(Expected(project, version, packages, tuple(dict.fromkeys(variants))))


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
    the missing ones a warning); every package of the recipe in every variant, and only those; a package of one
    version and its repository of one commit across the variants; an archive of a headers package (one per system,
    named by several variants) the same file; no local changes in a release stored on GitHub; each archive present
    and unchanged (``sha256_of``: the sha256 of a release's file, ``None`` when missing; not given: not checked)."""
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
            if name not in record.packages
        ]
        problems += [
            Diagnostic.error(
                ReleaseCode.PACKAGE_UNEXPECTED, f"{variant}: a package {name}, not published by the recipe"
            )
            for name in record.packages
            if name not in expected.packages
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
        for built in record.packages.values():
            sums.setdefault(built.archive, set()).add(built.sha256)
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
            hint="commit them, or release locally",
        )
        for variant, record in records.items()
        for name, source in record.sources.items()
        if source.changes
    ]


def _archives(records: Mapping[str, Record], sha256_of: Callable[[str], str | None]) -> list[Diagnostic]:
    problems: list[Diagnostic] = []
    checked: set[str] = set()
    for record in records.values():
        for built in record.packages.values():
            if built.archive in checked:
                continue
            checked.add(built.archive)
            found = sha256_of(built.archive)
            if found is None:
                problems.append(Diagnostic.error(ReleaseCode.ARCHIVE_MISSING, f"{built.archive}: not in the release"))
            elif found != built.sha256:
                problems.append(
                    Diagnostic.error(
                        ReleaseCode.ARCHIVE_CHANGED, f"{built.archive}: its sha256 is not the one of its record"
                    )
                )
    return problems


# --- the plain JSON data ---


def record_data(record: Record) -> dict[str, Any]:
    return {"schema": RECORD_SCHEMA, **_identity(record), **_variant_part(record)}


def manifest_data(manifest: Manifest) -> dict[str, Any]:
    expected = manifest.expected
    return {
        "schema": RELEASE_SCHEMA,
        "project": expected.project,
        "version": expected.version,
        "store": manifest.store.value,
        "packages": {
            name: {"kind": spec.kind.value, "depends": list(spec.depends), "test_depends": list(spec.test_depends)}
            for name, spec in expected.packages.items()
        },
        "expected_variants": list(expected.variants),
        "variants": {variant: _variant_part(record) for variant, record in manifest.variants.items()},
    }


def _identity(record: Record) -> dict[str, Any]:
    return {"project": record.project, "version": record.version, "variant": record.variant}


def _variant_part(record: Record) -> dict[str, Any]:
    built = record.built
    return {
        "built": {
            "where": built.where.value,
            "when": built.when,
            "csorchestrator": built.csorchestrator,
            "cscmake": built.cscmake,
        },
        "sources": {
            name: {"ref": s.ref, "commit": s.commit, "changes": s.changes} for name, s in record.sources.items()
        },
        "packages": {
            name: {
                "version": p.version,
                "configurations": [c.name for c in p.configurations],
                "archive": p.archive,
                "sha256": p.sha256,
            }
            for name, p in record.packages.items()
        },
    }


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


def manifest_from_data(data: object) -> Result[Manifest]:
    """A manifest from its plain JSON data; a wrong schema, a missing or wrong field: a diagnostic."""
    try:
        found = _mapping(data, "the manifest")
        _schema(found, RELEASE_SCHEMA)
        project, version = _text(found, "project"), _text(found, "version")
        packages = {
            name: PackageSpec(
                _enum(Package, _text(spec, "kind")),
                _texts(spec, "depends"),
                _texts(spec, "test_depends"),
            )
            for name, spec in _mappings(found, "packages").items()
        }
        expected = Expected(project, version, packages, _texts(found, "expected_variants"))
        variants = {
            variant: _record_part(part, project, version, variant)
            for variant, part in _mappings(found, "variants").items()
        }
        return Result.success(Manifest(_enum(Where, _text(found, "store")), expected, variants))
    except _FormatError as bad:
        return _refused(bad)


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
            name: Source(_text(s, "ref"), _text(s, "commit"), _flag(s, "changes"))
            for name, s in _mappings(data, "sources").items()
        },
        packages={
            name: PackageBuilt(
                version=_text(p, "version"),
                configurations=tuple(Configuration(c) for c in _texts(p, "configurations")),
                archive=_text(p, "archive"),
                sha256=_text(p, "sha256"),
            )
            for name, p in _mappings(data, "packages").items()
        },
    )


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
