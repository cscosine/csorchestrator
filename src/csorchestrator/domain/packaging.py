"""The steps that make a variant's part of a release (plan S3b), in the workspace's ``release/<variant>``:

- ``PackageStep`` (``package/<repo>``): a published repository's package, an archive of its build's install folder
  and what is known of it (its version, configurations, sha256: ``<archive's name>.csOrchestratorPackage``), in
  ``release/<variant>/<repo>``. A binaries package in every variant; a headers package in the first variant of each
  system only (``release.Expected.headers_from``).
- ``DeploymentStep`` (``deployment/<name>``, its repository before the name when it is not the project itself): a
  deployment its build made (csCMake's ``cs_deployment``), an archive per configuration it lists, and what is known of
  them (``.csOrchestratorDeployment``), in ``release/<variant>/deployments/<name>``. In every variant.
- ``RecordStep`` (``release-manifest``): the variant's part of the release manifest, its record (``release.Record``),
  from its packages, its deployments and the sources built:
  ``release/<variant>/<project>-<version>-<variant>.csOrchestratorManifestPart``. Not drawn in the graph: it needs
  every package.

- ``ReleaseStep`` (``release``, common): after every variant's part, the release made of the parts in the
  workspace: ``release/<project>-<version>/``, the manifest and the archives, flat, the files of a GitHub release's
  assets. The variants not built are a warning locally (a partial release).

The packages in the group ``package`` (one row in the tree, opened on demand).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from csorchestrator.domain.claims import Claim, File, Folder
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Deployment, Package, Published
from csorchestrator.domain.plan import resolve_need
from csorchestrator.domain.release import DEPLOYMENTS, record_file_name
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Step
from csorchestrator.domain.workspace import Area

PACKAGE_PREFIX = "package/"
DEPLOYMENT_PREFIX = "deployment/"
RECORD_ID = "release-manifest"
RELEASE_ID = "release"
PACKAGE_GROUP = "package"
DEPLOYMENT_GROUP = "deployment"


class PackagingSetting(StrEnum):
    """The values of a package or record step, by name (its run record)."""

    PACKAGE = "package"
    DEPLOYMENT = "deployment"
    REPOSITORY = "repository"
    KIND = "kind"
    FOLDER = "folder"
    FILE = "file"


class PackagingCode(StrEnum):
    VARIANT = "packaging.variant"
    BUILD_MISSING = "packaging.build-missing"
    BUILD_INSTALLS_NOTHING = "packaging.build-installs-nothing"
    BUILD_DEPLOYS_NOTHING = "packaging.build-deploys-nothing"


@dataclass(frozen=True)
class SourceOf:
    """A repository whose source a record names: its name and its checkout (by step id; ``None``: the project's own
    source, the project folder)."""

    repo: str
    checkout: str | None


def release_folder(variant: Variant) -> PurePosixPath:
    return Area.RELEASE.folder / variant.name


def deployment_folder(variant: Variant, name: str) -> PurePosixPath:
    """The archives of a deployment: ``release/<variant>/deployments/<name>``."""
    return release_folder(variant) / DEPLOYMENTS / name


def released_folder(project: str, version: str) -> PurePosixPath:
    """A release, as a GitHub release's assets: ``release/<project>-<version>``."""
    return Area.RELEASE.folder / f"{project}-{version}"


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
class DeploymentStep(Step):
    """The archives of ``deployment``, made by the build (``build``, a step id, also a need) of its repository in this
    variant, one per configuration it is made in. ``repository``: the graph's node of the repository."""

    group: str | None = DEPLOYMENT_GROUP
    project: str
    version: str
    deployment: Deployment
    build: str
    repository: str

    def __post_init__(self) -> None:
        if self.build not in self.needs:
            object.__setattr__(self, "needs", (self.build, *self.needs))

    @property
    def folder(self) -> PurePosixPath | None:
        variant = _variant_of(self)
        return None if variant is None else deployment_folder(variant, self.deployment.named_in(self.project))

    def validate(self) -> tuple[Diagnostic, ...]:
        return _in_a_variant(self)

    def validate_against(self, steps: Sequence[Step]) -> tuple[Diagnostic, ...]:
        """Its build: a step of the recipe in its variant, that makes deployments."""
        keys = {s.key: s for s in steps}
        found = resolve_need(self.build, self.scope, keys)
        if found is None:
            message = f"no step {self.build!r} to take the deployment {self.deployment.name} from"
            return (Diagnostic.error(PackagingCode.BUILD_MISSING, message, step=self.key),)
        if keys[found].deploys() is None:
            message = f"{found.describe()!r} makes no deployment: csCMake's builds do (cs_deployment)"
            return (Diagnostic.error(PackagingCode.BUILD_DEPLOYS_NOTHING, message, step=self.key),)
        return ()

    def claims(self) -> tuple[Claim, ...]:
        folder = self.folder
        if folder is None:
            return ()
        name = f"{self.deployment.name} of {self.deployment.repo}"
        return (Claim(Folder(folder), f"the deployment {name}, {self.project} {self.version}"),)

    def built_from(self) -> str | None:
        return self.repository

    def settings(self) -> tuple[tuple[str, str], ...]:
        return (
            (PackagingSetting.DEPLOYMENT, self.deployment.name),
            (PackagingSetting.REPOSITORY, self.deployment.repo),
            (PackagingSetting.FOLDER, str(self.folder)),
        )


@dataclass(frozen=True, kw_only=True)
class RecordStep(Step):
    """The record of this variant for the release ``project`` ``version``: of ``packages`` (each made by
    ``package/<repo>``, needs) and ``deployments`` (``deployment/<name>``, needs), the
    ``sources`` built, csCMake's checkout (its ref: the record's ``cscmake``; none: no csCMake)."""

    project: str
    version: str
    packages: tuple[str, ...]
    sources: tuple[SourceOf, ...]
    cscmake: str | None = None
    deployments: tuple[str, ...] = ()

    in_graph = False

    def __post_init__(self) -> None:
        missing = tuple(p for p in (*self.package_ids, *self.deployment_ids) if p not in self.needs)
        if missing:
            object.__setattr__(self, "needs", (*self.needs, *missing))

    @property
    def package_ids(self) -> tuple[str, ...]:
        return tuple(PACKAGE_PREFIX + p for p in self.packages)

    @property
    def deployment_ids(self) -> tuple[str, ...]:
        return tuple(DEPLOYMENT_PREFIX + d for d in self.deployments)

    @property
    def file(self) -> PurePosixPath | None:
        variant = _variant_of(self)
        if variant is None:
            return None
        return release_folder(variant) / record_file_name(self.project, self.version, variant.name)

    def validate(self) -> tuple[Diagnostic, ...]:
        return _in_a_variant(self)

    def claims(self) -> tuple[Claim, ...]:
        file = self.file
        return () if file is None else (Claim(File(file), f"the record of {self.project} {self.version}"),)

    def settings(self) -> tuple[tuple[str, str], ...]:
        return ((PackagingSetting.FILE, str(self.file)),)


@dataclass(frozen=True, kw_only=True)
class ReleaseStep(Step):
    """The release ``project`` ``version`` of the ``published`` repositories and the ``deployments``, built in
    ``variants`` against ``providers`` (name, version): made of the variants' parts (``release-manifest``, each a
    need), in ``release/<project>-<version>``."""

    project: str
    version: str
    published: tuple[Published, ...]
    variants: tuple[Variant, ...]
    providers: tuple[tuple[str, str], ...] = ()
    deployments: tuple[Deployment, ...] = ()

    in_graph = False

    def __post_init__(self) -> None:
        if RECORD_ID not in self.needs:
            object.__setattr__(self, "needs", (*self.needs, RECORD_ID))

    @property
    def folder(self) -> PurePosixPath:
        return released_folder(self.project, self.version)

    def claims(self) -> tuple[Claim, ...]:
        return (Claim(Folder(self.folder), f"the release {self.project} {self.version}"),)

    def settings(self) -> tuple[tuple[str, str], ...]:
        return ((PackagingSetting.FOLDER, str(self.folder)),)
