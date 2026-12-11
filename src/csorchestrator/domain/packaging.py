"""The steps that make a variant's part of a release (plan S3b), in the workspace's ``release/<variant>``:

- ``PackageStep`` (``package/<repo>``): a published repository's package, an archive of its build's install folder
  and what is known of it (its version, configurations, sha256: ``<archive's name>.csOrchestratorPackage``), in
  ``release/<variant>/<repo>``. A binaries package in every variant; a headers package in the first variant of each
  system only (``release.Expected.headers_from``).
- ``RecordStep`` (``release-manifest``): the variant's part of the release manifest, its record (``release.Record``),
  from its packages and the sources built:
  ``release/<variant>/<project>-<version>-<variant>.csOrchestratorManifestPart``. Not drawn in the graph: it needs
  every package.

The packages in the group ``package`` (one row in the tree, opened on demand). The release itself, made of the
records of every variant, is the release store's (S3c).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from csorchestrator.domain.claims import Claim, File, Folder
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Package
from csorchestrator.domain.plan import resolve_need
from csorchestrator.domain.release import RECORD_SUFFIX
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Step
from csorchestrator.domain.workspace import Area

PACKAGE_PREFIX = "package/"
RECORD_ID = "release-manifest"
PACKAGE_GROUP = "package"


class PackagingSetting(StrEnum):
    """The values of a package or record step, by name (its run record)."""

    PACKAGE = "package"
    KIND = "kind"
    FOLDER = "folder"
    FILE = "file"


class PackagingCode(StrEnum):
    VARIANT = "packaging.variant"
    BUILD_MISSING = "packaging.build-missing"
    BUILD_INSTALLS_NOTHING = "packaging.build-installs-nothing"


@dataclass(frozen=True)
class SourceOf:
    """A repository whose source a record names: its name and its checkout (by step id; ``None``: the project's own
    source, the project folder)."""

    repo: str
    checkout: str | None


def release_folder(variant: Variant) -> PurePosixPath:
    return Area.RELEASE.folder / variant.name


def _variant_of(step: Step) -> Variant | None:
    return step.scope.variant if isinstance(step.scope, PerVariant) else None


def _in_a_variant(step: Step) -> tuple[Diagnostic, ...]:
    if _variant_of(step) is not None:
        return ()
    return (Diagnostic.error(PackagingCode.VARIANT, f"{step.key.describe()!r} is not in a variant", step=step.key),)


@dataclass(frozen=True, kw_only=True)
class PackageStep(Step):
    """The package of ``repo``, made of the install folder of its build (``build``, a step id, also a need) in this
    variant; ``part``: the variant (binaries) or the system (headers), in the archive's name. ``repository``: the
    graph's node of the repository (its checkout, or the project's build). ``package_version``: the package's version
    as the recipe gives it, when its CMake files say another (``Repo.publish(version=)``); ``None``: read from them."""

    group: str | None = PACKAGE_GROUP
    project: str
    version: str
    repo: str
    kind: Package
    build: str
    part: str
    repository: str
    package_version: str | None = None

    def __post_init__(self) -> None:
        if self.build not in self.needs:
            object.__setattr__(self, "needs", (self.build, *self.needs))

    @property
    def folder(self) -> PurePosixPath | None:
        variant = _variant_of(self)
        return None if variant is None else release_folder(variant) / self.repo

    def validate(self) -> tuple[Diagnostic, ...]:
        return _in_a_variant(self)

    def validate_against(self, steps: Sequence[Step]) -> tuple[Diagnostic, ...]:
        """Its build: a step of the recipe in its variant, that installs."""
        keys = {s.key: s for s in steps}
        found = resolve_need(self.build, self.scope, keys)
        if found is None:
            return (
                Diagnostic.error(
                    PackagingCode.BUILD_MISSING, f"no step {self.build!r} to package {self.repo}", step=self.key
                ),
            )
        if keys[found].installed() is None:
            return (
                Diagnostic.error(
                    PackagingCode.BUILD_INSTALLS_NOTHING,
                    f"{found.describe()!r} installs nothing to package",
                    step=self.key,
                ),
            )
        return ()

    def claims(self) -> tuple[Claim, ...]:
        folder = self.folder
        if folder is None:
            return ()
        return (Claim(Folder(folder), f"the {self.kind.value} package of {self.repo} {self.project} {self.version}"),)

    def built_from(self) -> str | None:
        return self.repository

    def settings(self) -> tuple[tuple[str, str], ...]:
        return (
            (PackagingSetting.PACKAGE, self.repo),
            (PackagingSetting.KIND, self.kind.value),
            (PackagingSetting.FOLDER, str(self.folder)),
        )


@dataclass(frozen=True, kw_only=True)
class RecordStep(Step):
    """The record of this variant for the release ``project`` ``version``: of ``packages`` (each made by
    ``package/<repo>``, needs), the ``sources`` built, csCMake's checkout (its ref: the record's ``cscmake``; none:
    no csCMake)."""

    project: str
    version: str
    packages: tuple[str, ...]
    sources: tuple[SourceOf, ...]
    cscmake: str | None = None

    in_graph = False

    def __post_init__(self) -> None:
        missing = tuple(p for p in self.package_ids if p not in self.needs)
        if missing:
            object.__setattr__(self, "needs", (*self.needs, *missing))

    @property
    def package_ids(self) -> tuple[str, ...]:
        return tuple(PACKAGE_PREFIX + p for p in self.packages)

    @property
    def file(self) -> PurePosixPath | None:
        variant = _variant_of(self)
        if variant is None:
            return None
        return release_folder(variant) / f"{self.project}-{self.version}-{variant.name}{RECORD_SUFFIX}"

    def validate(self) -> tuple[Diagnostic, ...]:
        return _in_a_variant(self)

    def claims(self) -> tuple[Claim, ...]:
        file = self.file
        return () if file is None else (Claim(File(file), f"the record of {self.project} {self.version}"),)

    def settings(self) -> tuple[tuple[str, str], ...]:
        return ((PackagingSetting.FILE, str(self.file)),)
