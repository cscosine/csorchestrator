"""Build configurations: an axis of a step's actions, not of its scope (S2c). A build of one project in one variant is
one step; which of its configurations an action runs is chosen by the profile, per selection.

The set is open (csCMake has debug, release, relWithDebInfo, paranoid, coverage, sanitize, ...): a configuration is a
name, as the build system knows it.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, order=True)
class Configuration:
    name: str


class ConfigurationFilter(ABC):
    """Which configurations a selection keeps of each step it selects; a step without configurations (a checkout)
    is not filtered."""

    @abstractmethod
    def choose(self, configurations: Sequence[Configuration]) -> tuple[Configuration, ...]:
        """The configurations kept of a step's, in the step's order."""

    @abstractmethod
    def named(self) -> frozenset[Configuration]:
        """The configurations it names: each must be one of a step it selects."""


@dataclass(frozen=True)
class AllConfigurations(ConfigurationFilter):
    def choose(self, configurations: Sequence[Configuration]) -> tuple[Configuration, ...]:
        return tuple(configurations)

    def named(self) -> frozenset[Configuration]:
        return frozenset()


@dataclass(frozen=True)
class OnlyConfigurations(ConfigurationFilter):
    configurations: frozenset[Configuration]

    def choose(self, configurations: Sequence[Configuration]) -> tuple[Configuration, ...]:
        return tuple(c for c in configurations if c in self.configurations)

    def named(self) -> frozenset[Configuration]:
        return self.configurations


EVERY_CONFIGURATION = AllConfigurations()


def describe_configurations(configurations: Sequence[Configuration]) -> str:
    """``debug, release``."""
    return ", ".join(c.name for c in configurations)
