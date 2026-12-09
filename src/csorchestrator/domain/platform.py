"""What a build variant is made of: closed sets, each value spelled as csCMake spells it (its csv1 variants,
``presets/csv1/variants.json``). The build configurations are not part of it: they are an axis of a build's actions
(``domain.configuration``)."""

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
    GENERIC = "generic"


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
