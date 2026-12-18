"""The step of a recipe's providers (``provide``, one per variant): their packages into ``<workspace>/libs/<variant>``
(``domain.providing``)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

from csorchestrator.domain.claims import Claim, Folder
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.platform import Difference, avoid_order
from csorchestrator.domain.providing import DIFFERENCE, ProviderRequest, ProvidingCode, Wanted, libs_folder
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Step

PROVIDE_ID = "provide"


class ProvideSetting(StrEnum):
    """The values of a provide step, by name (its run record)."""

    PROVIDERS = "providers"
    AVOID = "avoid"
    FROM = "from"


@dataclass(frozen=True, kw_only=True)
class TakesProviders(Step):
    """A step of one variant that takes packages of providers: the recipe's ``requests``, and through them the
    chain."""

    requests: tuple[ProviderRequest, ...]
    system: str
    """This variant's system: the one of the headers packages taken."""
    avoid: tuple[Difference, ...] = tuple(Difference)
    """The differences of a provider's variant from this one, in the order they are avoided (``most_compatible``)."""
    host: str | None = None
    """Where the providers' repositories are (``https://github.com/me``): those of the recipe, unless it says none."""
    folders: tuple[tuple[str, Path], ...] = ()
    """The release folders of this machine, by provider (``[providers.<name>] folder``); a provider without one: its
    GitHub release."""

    @property
    def variant(self) -> Variant | None:
        return self.scope.variant if isinstance(self.scope, PerVariant) else None

    def folder(self, provider: str) -> Path | None:
        return dict(self.folders).get(provider)

    @property
    def wanted(self) -> Wanted:
        """What its variant takes."""
        assert self.variant is not None  # validate says so before any run
        return Wanted(self.variant, self.requests, self.system, self.avoid, self.host)


@dataclass(frozen=True, kw_only=True)
class ProvideStep(TakesProviders):
    """The providers' packages the repositories of this variant are built against, in the workspace."""

    def validate(self) -> tuple[Diagnostic, ...]:
        if self.variant is not None:
            return ()
        return (Diagnostic.error(ProvidingCode.VARIANT, f"{self.key.describe()!r} is not in a variant", step=self.key),)

    def claims(self) -> tuple[Claim, ...]:
        variant = self.variant
        if variant is None:
            return ()
        return (Claim(Folder(libs_folder(variant)), "the providers' packages"),)

    def settings(self) -> tuple[tuple[str, str], ...]:
        folders = "; ".join(f"{name}: {folder}" for name, folder in self.folders)
        published = f"GitHub releases of {self.host}" if self.host is not None else ""
        return (
            (ProvideSetting.PROVIDERS, ", ".join(r.describe() for r in self.requests)),
            (ProvideSetting.AVOID, ", ".join(DIFFERENCE[d] for d in avoid_order(self.avoid))),
            (
                ProvideSetting.FROM,
                "; ".join(part for part in (folders, published) if part),
            ),
        )


def choose_providers(steps: Sequence[Step], folders: Mapping[str, Path]) -> tuple[Step, ...]:
    """The steps with the developer's release folders (by provider) applied: every one, a provider of the chain's
    too."""
    chosen = tuple(sorted(folders.items()))
    return tuple(replace(s, folders=chosen) if isinstance(s, TakesProviders) else s for s in steps)
