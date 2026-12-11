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


class Difference(Enum):
    """How a provider's package of another variant than the consumer's still fits it (``compatible``), in the order
    a difference weighs: a package without any is the consumer's own variant's."""

    GENERIC = "generic"
    """The generic code of the consumer's family (an ``orin`` consumer): it runs, untuned."""
    COMPILER = "compiler"
    """Another compiler of the same C++ library (gcc and clang on Linux: libstdc++; MSVC and clang-cl: MSVC's)."""
    COMPILER_VERSION = "compiler-version"
    """An older MSVC than the consumer's (binary compatible from 2015 on), or another of the same compiler."""
    GENERATOR = "generator"
    """Another generator: what is installed does not depend on it (the configurations are checked apart)."""


_RUNTIME = {
    Compiler.GCC: "libstdc++",
    Compiler.CLANG: "libstdc++",
    Compiler.APPLE_CLANG: "libc++",
    Compiler.MSVC: "msvc",
    Compiler.MSVC_CLANG: "msvc",
}
"""The C++ library a compiler's code links (csCMake's: clang on Linux with libstdc++)."""

_MSVC_YEAR = {
    CompilerVersion.MSVC_2022: 2022,
    CompilerVersion.MSVC_2026: 2026,
    Generator.VISUAL_STUDIO_2022: 2022,
    Generator.VISUAL_STUDIO_2026: 2026,
}


def _msvc_year(platform: Platform) -> int | None:
    """The MSVC of a Windows platform, when it says it (its compiler version, else its Visual Studio)."""
    return _MSVC_YEAR.get(platform.compiler_version) or _MSVC_YEAR.get(platform.generator)


def compatible(candidate: Platform, target: Platform) -> tuple[Difference, ...] | None:
    """Whether a package built for ``candidate`` fits a consumer built for ``target``, and how it differs from it;
    ``None``: it does not (another OS, OS version or architecture; made for another machine; another C++ library; a
    newer MSVC than the consumer's)."""
    if (candidate.host, candidate.os_version, candidate.architecture) != (
        target.host,
        target.os_version,
        target.architecture,
    ):
        return None
    tuned = candidate.architecture_variant
    if tuned != target.architecture_variant and tuned is not ArchitectureVariant.GENERIC:
        return None
    if _RUNTIME[candidate.compiler] != _RUNTIME[target.compiler]:
        return None
    built, using = _msvc_year(candidate), _msvc_year(target)
    if built is not None and using is not None and built > using:
        return None
    found = [
        (Difference.GENERIC, tuned != target.architecture_variant),
        (Difference.COMPILER, candidate.compiler != target.compiler),
        (Difference.COMPILER_VERSION, (candidate.compiler_version, built) != (target.compiler_version, using)),
        (Difference.GENERATOR, candidate.generator != target.generator),
    ]
    return tuple(d for d, differs in found if differs)


def avoid_order(avoid: Sequence[Difference] = ()) -> tuple[Difference, ...]:
    """The differences in the order they are avoided: ``avoid`` first, then the others in ``Difference``'s order."""
    return (*avoid, *(d for d in Difference if d not in avoid))


def most_compatible(
    candidates: Sequence[tuple[str, Platform]], target: Platform, avoid: Sequence[Difference] = ()
) -> tuple[str, tuple[Difference, ...]] | None:
    """The candidate (by name) whose package fits ``target`` best, and how it differs: without the first difference
    of ``avoid_order(avoid)`` if one can, then without the next, and so on; among equals the first. By default
    ``Difference``'s order: the machine's own code before the consumer's compiler. ``None``: none fits (a consumer's
    variant choosing a provider's package)."""
    fitting = [(name, d) for name, platform in candidates if (d := compatible(platform, target)) is not None]
    if not fitting:
        return None
    order = avoid_order(avoid)
    return min(fitting, key=lambda found: [d in found[1] for d in order])
