"""The step of the system's packages (``system``, one per Linux variant): those its repositories need and those of the
providers' packages they use (``domain.system``): looked for before anything else runs."""

from dataclasses import dataclass
from enum import StrEnum

from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Step
from csorchestrator.domain.system import SystemPackage

SYSTEM_ID = "system"


class SystemSetting(StrEnum):
    """The values of a system step, by name (its run record)."""

    APT = "apt"


@dataclass(frozen=True, kw_only=True)
class SystemStep(Step):
    """On a developer's machine: looked for, never installed. On a runner: installed."""

    own: tuple[SystemPackage, ...] = ()
    """What the project's repositories need; what the providers' packages need is in their manifests."""

    @property
    def variant(self) -> Variant | None:
        return self.scope.variant if isinstance(self.scope, PerVariant) else None

    def settings(self) -> tuple[tuple[str, str], ...]:
        return ((SystemSetting.APT, ", ".join(p.describe() for p in self.own)),)
