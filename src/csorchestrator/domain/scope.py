"""Scope: where a step runs in the matrix of variants. One plan holds every variant: a common step (a checkout) is
there once, the steps of each variant (a build) once per variant."""

from abc import ABC, abstractmethod
from dataclasses import dataclass


class Scope(ABC):
    @abstractmethod
    def describe(self) -> str: ...

    @abstractmethod
    def describe_step(self, step_id: str) -> str:
        """How a step of this scope is named to the user."""

    @abstractmethod
    def variants(self) -> frozenset["Variant"]:
        """The variants this scope belongs to (none: common)."""

    @abstractmethod
    def admitted_by(self, variants: frozenset["Variant"]) -> bool:
        """Whether a step of this scope runs when a profile keeps only ``variants``."""


@dataclass(frozen=True)
class Common(Scope):
    """Done once for the whole run, shared by every variant."""

    def describe(self) -> str:
        return "common to every variant"

    def describe_step(self, step_id: str) -> str:
        return step_id

    def variants(self) -> frozenset["Variant"]:
        return frozenset()

    def admitted_by(self, variants: frozenset["Variant"]) -> bool:
        return True  # shared by every variant: needed by whichever ones run


@dataclass(frozen=True)
class Variant:
    """One combination of the matrix. Only its name in S0; its typed parts (OS, architecture, compiler, build type)
    come with the builds (S2)."""

    name: str


@dataclass(frozen=True)
class PerVariant(Scope):
    variant: Variant

    def describe(self) -> str:
        return f"variant {self.variant.name}"

    def describe_step(self, step_id: str) -> str:
        return f"{step_id} [{self.variant.name}]"

    def variants(self) -> frozenset[Variant]:
        return frozenset({self.variant})

    def admitted_by(self, variants: frozenset[Variant]) -> bool:
        return self.variant in variants


COMMON = Common()
