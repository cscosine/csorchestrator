"""What a build variant is made of: closed sets, each value spelled as csCMake spells it (its csv1 variants,
``presets/csv1/variants.json``). The build configurations are not part of it: they are an axis of a build's actions
(``domain.configuration``)."""

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum


class Host(Enum):
    LINUX = "linux"
    MACOS = "macos"
    WINDOWS = "windows"


class OsVersion(Enum):
    UBUNTU_22_04 = "ubuntu22.04"
    UBUNTU_24_04 = "ubuntu24.04"
    UBUNTU_26_04 = "ubuntu26.04"
    MACOS_15 = "macos15"
    MACOS_26 = "macos26"
    WINDOWS_10 = "v10"


class Architecture(Enum):
    X64 = "x64"
    ARM64 = "arm64"


class ArchitectureVariant(Enum):
    """The machine an architecture's code is made for: ``GENERIC``, the baseline (it runs on every machine of the
    architecture), or one family of machines (tuned for it, it runs only there)."""

    GENERIC = "generic"
    ORIN = "orin"
    """NVIDIA Jetson Orin (AGX, NX, Nano; JetPack 6): one CPU, Cortex-A78AE, one GPU, ``sm_87``."""


class Compiler(Enum):
    GCC = "gcc"
    CLANG = "clang"
    APPLE_CLANG = "appleclang"
    MSVC = "msvc"
    MSVC_CLANG = "msvcclang"


class CompilerVersion(Enum):
    DEFAULT = "default"
    MSVC_2022 = "msvc_2022_17"
    MSVC_2026 = "msvc_2026_18"


class Generator(Enum):
    NINJA = "ninja"
    NINJA_MULTI_CONFIG = "ninjamulticonfig"
    VISUAL_STUDIO_2022 = "msvc2022"
    VISUAL_STUDIO_2026 = "msvc2026"
    XCODE = "xcode"

    @property
    def multi_config(self) -> bool:
        """One build folder and one configure for every configuration."""
        return self is not Generator.NINJA


@dataclass(frozen=True, kw_only=True)
class Platform:
    host: Host
    os_version: OsVersion
    architecture: Architecture
    compiler: Compiler
    generator: Generator
    architecture_variant: ArchitectureVariant = ArchitectureVariant.GENERIC
    compiler_version: CompilerVersion = CompilerVersion.DEFAULT

    @property
    def family(self) -> "Platform":
        """The platform without its architecture variant (as ``GENERIC``): the variants of one family differ only in
        the machine they are made for."""
        return dataclasses.replace(self, architecture_variant=ArchitectureVariant.GENERIC)


class Match(Enum):
    """How a platform's code fits a target platform of its family."""

    EXACT = "exact"
    """Made for the target's machine."""
    FALLBACK = "fallback"
    """The generic code of the family: it runs on the target, untuned."""


def match(candidate: Platform, target: Platform) -> Match | None:
    """Whether ``candidate``'s code fits ``target``: of the target's architecture variant, else generic of its family;
    ``None``: another family, or made for another machine."""
    if candidate.family != target.family:
        return None
    if candidate.architecture_variant == target.architecture_variant:
        return Match.EXACT
    return Match.FALLBACK if candidate.architecture_variant is ArchitectureVariant.GENERIC else None


def best_match(candidates: Sequence[Platform], target: Platform) -> Platform | None:
    """The candidate that fits ``target`` best: the exact one, else the generic one of its family, else none (a
    consumer's variant choosing a provider's package)."""
    fitting = [(m, c) for c in candidates if (m := match(c, target)) is not None]
    exact = [c for m, c in fitting if m is Match.EXACT]
    ranked = exact or [c for _, c in fitting]
    return ranked[0] if ranked else None
