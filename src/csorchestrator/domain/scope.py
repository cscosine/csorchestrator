"""Scope: where a step runs in the matrix of variants. One plan holds every variant: a common step (a checkout) is
there once, the steps of each variant (a build) once per variant."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from csorchestrator.domain.platform import Platform


class Scope(ABC):
    @abstractmethod
    def describe(self) -> str: ...

    @abstractmethod
    def describe_step(self, step_id: str) -> str:
        """How a step of this scope is named to the user."""

    @abstractmethod
    def variants(self) -> frozenset["Variant"]:
        """The variants this scope belongs to (none: common)."""


@dataclass(frozen=True)
class Common(Scope):
    """Done once for the whole run, shared by every variant."""

    def describe(self) -> str:
        return "common to every variant"

    def describe_step(self, step_id: str) -> str:
        return step_id

    def variants(self) -> frozenset["Variant"]:
        return frozenset()


@dataclass(frozen=True)
class Variant:
    """One combination of the matrix, by its name (csCMake's id, e.g.
    ``csv1-linux-ubuntu24.04-x64-generic-gcc-default-ninja``). ``platform``: its typed parts, for a build variant;
    ``None`` for a variant that is only a name (the fake steps of the smoke project)."""

    name: str
    platform: Platform | None = None


@dataclass(frozen=True)
class PerVariant(Scope):
    variant: Variant

    def describe(self) -> str:
        return f"variant {self.variant.name}"

    def describe_step(self, step_id: str) -> str:
        return f"{step_id} [{self.variant.name}]"

    def variants(self) -> frozenset[Variant]:
        return frozenset({self.variant})


COMMON = Common()
