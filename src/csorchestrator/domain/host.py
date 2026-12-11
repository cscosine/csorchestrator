"""Which variants of a recipe run on this host (plan S4a). The host's platform (``HostPlatform``, found by the probe of
the toolbox) against each variant's: its system, OS version and architecture, the machine its code is made for, its
compiler and generator installed. Per family (``Platform.family``) the most specific variant is the default: on a
Jetson Orin a recipe's ``orin`` variant runs, and the ``generic`` one of the same family, which runs there too, is off
unless chosen (e.g. to compare the two); without an ``orin`` variant the ``generic`` one runs
(``domain.platform.match``)."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from csorchestrator.domain.platform import (
    Architecture,
    ArchitectureVariant,
    Compiler,
    CompilerVersion,
    Generator,
    Host,
    Match,
    OsVersion,
    Platform,
    match,
)
from csorchestrator.domain.scope import Variant


class Unrunnable(Enum):
    """Why a variant does not run on this host."""

    HOST = "host"
    """Another operating system."""
    OS_VERSION = "os-version"
    """Another version of the operating system (or one csCMake does not know)."""
    ARCHITECTURE = "architecture"
    ARCHITECTURE_VARIANT = "architecture-variant"
    """Code made for another machine."""
    COMPILER = "compiler"
    """Its compiler is not installed."""
    COMPILER_VERSION = "compiler-version"
    """Its compiler is, not in its version."""
    GENERATOR = "generator"
    """Its CMake generator is not installed."""

    def describe(self) -> str:
        return _WORDS[self]


class OffByDefault(Enum):
    """Why a variant that runs on this host is built only when chosen."""

    MORE_SPECIFIC = "more-specific"
    """Its family has a variant made for this machine, the default."""

    def describe(self) -> str:
        return _WORDS[self]


HostVerdict = Unrunnable | OffByDefault | None
"""A variant on this host: ``None``, it runs (by default); ``OffByDefault``, it runs when chosen; ``Unrunnable``,
it does not run here."""


_WORDS = {
    Unrunnable.HOST: "another operating system",
    Unrunnable.OS_VERSION: "another version of the operating system",
    Unrunnable.ARCHITECTURE: "another architecture",
    Unrunnable.ARCHITECTURE_VARIANT: "made for another machine",
    Unrunnable.COMPILER: "its compiler is not installed",
    Unrunnable.COMPILER_VERSION: "its compiler is not installed in its version",
    Unrunnable.GENERATOR: "its CMake generator is not installed",
    OffByDefault.MORE_SPECIFIC: "off by default: a variant of its family made for this machine runs",
}


@dataclass(frozen=True, kw_only=True)
class HostPlatform:
    """This host: its system, OS version (``None``: one csCMake does not know), architecture, the machine
    (``architecture_variant``), and what is installed: compilers, their versions (``DEFAULT``: the compiler as found;
    MSVC by Visual Studio version), CMake generators."""

    host: Host
    os_version: OsVersion | None
    architecture: Architecture
    architecture_variant: ArchitectureVariant = ArchitectureVariant.GENERIC
    compilers: frozenset[Compiler] = frozenset()
    compiler_versions: frozenset[CompilerVersion] = frozenset({CompilerVersion.DEFAULT})
    generators: frozenset[Generator] = frozenset()

    def as_target(self, platform: Platform) -> Platform:
        """``platform`` built for this host's machine: the target its family matches against."""
        return Platform(
            host=self.host,
            os_version=platform.os_version,
            architecture=self.architecture,
            architecture_variant=self.architecture_variant,
            compiler=platform.compiler,
            compiler_version=platform.compiler_version,
            generator=platform.generator,
        )


def unrunnable(platform: Platform, host: HostPlatform) -> Unrunnable | None:
    """Why ``platform`` cannot run on ``host`` by itself (its family's other variants aside); ``None``: it can."""
    if platform.host is not host.host:
        return Unrunnable.HOST
    if platform.os_version is not host.os_version:
        return Unrunnable.OS_VERSION
    if platform.architecture is not host.architecture:
        return Unrunnable.ARCHITECTURE
    if match(platform, host.as_target(platform)) is None:
        return Unrunnable.ARCHITECTURE_VARIANT
    if platform.compiler not in host.compilers:
        return Unrunnable.COMPILER
    if platform.compiler_version not in host.compiler_versions:
        return Unrunnable.COMPILER_VERSION
    if platform.generator not in host.generators:
        return Unrunnable.GENERATOR
    return None


def runnable_here(variants: Sequence[Variant], host: HostPlatform) -> dict[Variant, HostVerdict]:
    """Each variant, ``None`` when it runs on ``host`` by default, else why not. A variant that is only a name (no
    platform) runs everywhere. Of a family, a variant made for this machine runs and its generic one only when chosen
    (``OffByDefault.MORE_SPECIFIC``)."""
    verdicts: dict[Variant, HostVerdict] = {
        v: unrunnable(v.platform, host) if v.platform is not None else None for v in variants
    }
    exact_families = {
        v.platform.family
        for v, reason in verdicts.items()
        if reason is None
        and v.platform is not None
        and match(v.platform, host.as_target(v.platform)) is Match.EXACT
        and v.platform.architecture_variant is not ArchitectureVariant.GENERIC
    }
    for v, reason in verdicts.items():
        if (
            reason is None
            and v.platform is not None
            and v.platform.architecture_variant is ArchitectureVariant.GENERIC
            and v.platform.family in exact_families
        ):
            verdicts[v] = OffByDefault.MORE_SPECIFIC
    return verdicts
