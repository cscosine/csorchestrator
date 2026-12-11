"""Providers (plan S3d): the releases of other projects a recipe builds against.

``ProvideStep`` (``provide/<provider>``, one per variant, group ``provide``): the packages of the provider the
recipe's repositories depend on, and theirs (the release's ``depends``), unpacked into ``<workspace>/libs/<variant>/
<package>``, where csCMake's ``CMAKE_PREFIX_PATH`` finds them. The release's variant: the consumer's, else its generic
twin (``candidates``, best first); a headers package: the one of the consumer's system. Each binaries package holds
the configurations a multi-config consumer builds (its configure needs every one).

Where the release is: a folder of this machine (``folder``, the developer's ``[providers.<name>] folder`` in
``cs-workspace.local.toml``: a local release, a warning in every run); none: the provider's GitHub release (S3g).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path, PurePosixPath

from csorchestrator.domain.claims import Claim, Folder
from csorchestrator.domain.configuration import Configuration, describe_configurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Step
from csorchestrator.domain.workspace import Area

PROVIDE_PREFIX = "provide/"
PROVIDE_GROUP = "provide"


class ProvidingCode(StrEnum):
    VARIANT = "provide.variant"
    CHOICE_UNKNOWN = "provide.choice-unknown"


class ProvideSetting(StrEnum):
    """The values of a provide step, by name (its run record)."""

    PROVIDER = "provider"
    VERSION = "version"
    PACKAGES = "packages"
    FROM = "from"
    CONFIGURATIONS = "configurations"


def libs_folder(variant: Variant) -> PurePosixPath:
    """Where the providers' packages of ``variant`` are: ``libs/<variant>`` (csCMake's ``CMAKE_PREFIX_PATH``)."""
    return Area.LIBS.folder / variant.name


@dataclass(frozen=True, kw_only=True)
class ProvideStep(Step):
    """The ``packages`` of ``provider`` ``version`` the recipe names (theirs come too), in this variant."""

    group: str | None = PROVIDE_GROUP
    provider: str
    version: str
    packages: tuple[str, ...]
    candidates: tuple[str, ...]
    """The release's variants that fit this one, best first: this one, then its generic twin."""
    system: str
    """This variant's system: the one of the headers packages taken."""
    configurations_needed: tuple[Configuration, ...] = ()
    """What each binaries package must hold (a multi-config consumer: every configuration it builds); none: no check."""
    folder: Path | None = None
    """The release folder of this machine (``[providers.<name>] folder``); none: the provider's GitHub release."""

    @property
    def variant(self) -> Variant | None:
        return self.scope.variant if isinstance(self.scope, PerVariant) else None

    def validate(self) -> tuple[Diagnostic, ...]:
        if self.variant is not None:
            return ()
        return (Diagnostic.error(ProvidingCode.VARIANT, f"{self.key.describe()!r} is not in a variant", step=self.key),)

    def claims(self) -> tuple[Claim, ...]:
        """The packages named; those they depend on are claimed when the run reads the release."""
        variant = self.variant
        if variant is None:
            return ()
        what = f"{self.provider} {self.version}"
        return tuple(Claim(Folder(libs_folder(variant) / p), f"{p} of {what}") for p in self.packages)

    def settings(self) -> tuple[tuple[str, str], ...]:
        return (
            (ProvideSetting.PROVIDER, self.provider),
            (ProvideSetting.VERSION, self.version),
            (ProvideSetting.PACKAGES, ", ".join(self.packages)),
            (ProvideSetting.FROM, str(self.folder) if self.folder is not None else "its GitHub release"),
            (ProvideSetting.CONFIGURATIONS, describe_configurations(self.configurations_needed)),
        )


def choose_providers(steps: Sequence[Step], folders: Mapping[str, Path]) -> Result[tuple[Step, ...]]:
    """The steps with the developer's release folders (by provider) applied; a folder for a provider the recipe does
    not have is an error."""
    providers = {s.provider for s in steps if isinstance(s, ProvideStep)}
    unknown = sorted(set(folders) - providers)
    if unknown:
        return Result.failure(
            Diagnostic.error(
                ProvidingCode.CHOICE_UNKNOWN,
                f"a release folder for {name!r}, which is not a provider of the recipe",
                hint="the providers: " + (", ".join(sorted(providers)) or "none"),
            )
            for name in unknown
        )
    return Result.success(
        tuple(
            replace(s, folder=folders[s.provider]) if isinstance(s, ProvideStep) and s.provider in folders else s
            for s in steps
        )
    )
