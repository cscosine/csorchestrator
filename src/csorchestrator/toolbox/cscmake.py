"""csCMake's naming (its csv1 presets): the variants, their configurations, the presets of a build, and the builder of
the project API (``CsCMake``). A recipe's::

    from csorchestrator.api import DEBUG, RELEASE, Architecture, Compiler, CsCMake, Generator, Host, OsVersion, cscmake

    linux_gcc = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
    p = Project("libs", variants=(linux_gcc, *cscmake.default_variants(Host.MACOS)))
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import PurePosixPath

from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.cscmake_build import BuildOrder, BuildSource, ConfigurationPresets, CsCMakeBuild
from csorchestrator.domain.platform import (
    Architecture,
    ArchitectureVariant,
    Compiler,
    CompilerVersion,
    Generator,
    Host,
    OsVersion,
    Platform,
)
from csorchestrator.domain.quality import Check
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.workspace import CSCMAKE

__all__ = ["default_variants", "orin_variants", "variant"]
"""What of it is public (``csorchestrator.api``), beside the builder and the configurations the API names itself."""

FOLDER = CSCMAKE
"""Where every csCMake build finds csCMake, ``<workspace>/src/csCMake`` (where a repository's checkout goes by
default): the step that puts it there (a checkout, a release
download) is a need of each build (``CsCMake.requires``: the project API finds it by this folder)."""

SCHEMA = "csv1"
"""The first word of csCMake's variant ids."""

DEBUG = Configuration("debug")
RELEASE = Configuration("release")
REL_WITH_DEB_INFO = Configuration("relWithDebInfo")
PARANOID = Configuration("paranoid")
CONFIGURATIONS = (DEBUG, RELEASE, REL_WITH_DEB_INFO, PARANOID)
"""csCMake's build configurations, in the order its workflows run them."""


def variant(
    host: Host,
    os_version: OsVersion,
    architecture: Architecture,
    compiler: Compiler,
    generator: Generator,
    *,
    architecture_variant: ArchitectureVariant = ArchitectureVariant.GENERIC,
    compiler_version: CompilerVersion = CompilerVersion.DEFAULT,
) -> Variant:
    """A csCMake variant, named by its csv1 id (``csv1-linux-ubuntu24.04-x64-generic-gcc-default-ninja``)."""
    platform = Platform(
        host=host,
        os_version=os_version,
        architecture=architecture,
        architecture_variant=architecture_variant,
        compiler=compiler,
        compiler_version=compiler_version,
        generator=generator,
    )
    parts = (host, os_version, architecture, architecture_variant, compiler, compiler_version, generator)
    return Variant("-".join((SCHEMA, *(p.value for p in parts))), platform)


class BuildFolders(Enum):
    """The variant's name in a project's build folders, as the csCMake layout it includes gives it."""

    LONG = "long"
    """Its id (the layouts ``src``, ``standalone``)."""
    SHORT = "short"
    """Its short name (``src-short``, ``standalone-short``): deep sources clear of the path length limit of Windows."""


_SHORT_PARTS: Mapping[Enum, str] = {
    Architecture.X64: "x64",
    Architecture.ARM64: "a64",
    ArchitectureVariant.GENERIC: "g",
    ArchitectureVariant.ORIN: "o",
    Compiler.GCC: "g",
    Compiler.CLANG: "c",
    Compiler.APPLE_CLANG: "ac",
    Compiler.MSVC: "m",
    Compiler.MSVC_CLANG: "mc",
    CompilerVersion.DEFAULT: "d",
    CompilerVersion.MSVC_2022: "22",
    CompilerVersion.MSVC_2026: "26",
    Generator.NINJA: "n",
    Generator.NINJA_MULTI_CONFIG: "nm",
    Generator.VISUAL_STUDIO_2022: "ms22",
    Generator.VISUAL_STUDIO_2026: "ms26",
    Generator.XCODE: "xc",
}


def short_name(of: Platform) -> str:
    """csCMake's short name of a variant (``CSCMAKE_CSV1_SUB_DIR_SHORT`` of its presets): ``v1lu24.04x64ggdn``."""
    version = of.os_version.value.replace("ubuntu", "u").replace("macos", "m")
    parts = (of.architecture, of.architecture_variant, of.compiler, of.compiler_version, of.generator)
    return "".join((SCHEMA.removeprefix("cs"), of.host.value[0], version, *(_SHORT_PARTS[p] for p in parts)))


def default_variants(host: Host | None = None) -> tuple[Variant, ...]:
    """The variants a project builds unless it says otherwise, those of ``host`` only when given: Ubuntu 22.04 /
    24.04 / 26.04 (x64: Ninja Multi-Config, arm64: Ninja; gcc and clang), Windows (Visual Studio 2022 and 2026; MSVC
    and clang-cl), macOS 15 / 26 (arm64, Apple Clang; Ninja Multi-Config and Xcode). A run keeps those of this
    host's machine (``domain.host``); a recipe adds the variants of a machine of its own to them (``orin_variants``)."""
    linux = tuple(
        variant(Host.LINUX, os_version, architecture, compiler, generator)
        for os_version in (OsVersion.UBUNTU_22_04, OsVersion.UBUNTU_24_04, OsVersion.UBUNTU_26_04)
        for architecture, generator in (
            (Architecture.X64, Generator.NINJA_MULTI_CONFIG),
            (Architecture.ARM64, Generator.NINJA),
        )
        for compiler in (Compiler.GCC, Compiler.CLANG)
    )
    windows = tuple(
        variant(Host.WINDOWS, OsVersion.WINDOWS_10, Architecture.X64, compiler, generator)
        for compiler in (Compiler.MSVC, Compiler.MSVC_CLANG)
        for generator in (Generator.VISUAL_STUDIO_2022, Generator.VISUAL_STUDIO_2026)
    )
    macos = tuple(
        variant(Host.MACOS, os_version, Architecture.ARM64, Compiler.APPLE_CLANG, generator)
        for os_version in (OsVersion.MACOS_15, OsVersion.MACOS_26)
        for generator in (Generator.NINJA_MULTI_CONFIG, Generator.XCODE)
    )
    every = (*linux, *windows, *macos)
    return tuple(v for v in every if host is None or (v.platform is not None and v.platform.host is host))


def orin_variants() -> tuple[Variant, ...]:
    """The variants of an NVIDIA Jetson Orin (AGX, NX, Nano: one CPU, one GPU), for a recipe to add to the default
    ones: Ubuntu 22.04 (JetPack 6) and 24.04 (JetPack 7.2), arm64, gcc and clang, Ninja, made for the Orin (csCMake:
    ``-mcpu=cortex-a78``, CUDA ``sm_87``). Each has a generic twin among the default ones (its family): on an Orin
    the ``orin`` one runs and the generic one only when chosen; elsewhere the ``orin`` one does not run."""
    return tuple(
        variant(
            Host.LINUX,
            os_version,
            Architecture.ARM64,
            compiler,
            Generator.NINJA,
            architecture_variant=ArchitectureVariant.ORIN,
        )
        for os_version in (OsVersion.UBUNTU_22_04, OsVersion.UBUNTU_24_04)
        for compiler in (Compiler.GCC, Compiler.CLANG)
    )


def presets(of: Variant, configuration: Configuration) -> ConfigurationPresets:
    """csCMake's presets of a configuration in a variant: ``<variant>-<configuration>`` to configure (a multi-config
    generator: ``<variant>``, for all), ``build-``, ``install-``, ``test-<variant>-<configuration>``."""
    each = f"{of.name}-{configuration.name}"
    multi_config = of.platform is not None and of.platform.generator.multi_config
    return ConfigurationPresets(
        configuration=configuration,
        configure=of.name if multi_config else each,
        build=f"build-{each}",
        install=f"install-{each}",
        test=f"test-{each}",
    )


def build(
    *,
    id: str,
    source: BuildSource,
    variant: Variant,
    configurations: Sequence[Configuration],
    cscmake: str | None = None,
    needs: tuple[str, ...] = (),
    title: str = "",
    tags: frozenset[str] = frozenset(),
    order: BuildOrder = BuildOrder.BY_PHASE,
    folders: BuildFolders = BuildFolders.LONG,
) -> CsCMakeBuild:
    """A build of ``source`` in ``variant`` with csCMake's presets. ``cscmake``: the step that puts csCMake in
    ``<workspace>/src/csCMake`` (a need); ``needs``: the builds it needs, in the same variant; ``order``: its
    configurations phase by phase (every one built before any is tested) or one after the other; ``folders``: the
    names of its build folders, those of the layout the source includes."""
    short = short_name(variant.platform) if folders is BuildFolders.SHORT and variant.platform is not None else None
    return CsCMakeBuild(
        id=id,
        title=title,
        tags=tags,
        source=source,
        presets=tuple(presets(variant, c) for c in configurations),
        order=order,
        short_variant=short,
        scope=PerVariant(variant),
        needs=(*((cscmake,) if cscmake is not None else ()), *needs),
    )


@dataclass(frozen=True, init=False)
class CsCMake:
    """The csCMake builder of the project API (``Repo.build``): a repository built with csCMake's presets in
    ``configurations``, in ``order`` (phase by phase, every configuration built before any is tested, or one
    configuration after the other); its builds need csCMake in ``<workspace>/src/csCMake`` (``requires``)::

        p.repo("fmt", ref="v12.2.1").build(CsCMake(DEBUG, RELEASE))

    ``folders``: the names of its build folders, ``BuildFolders.SHORT`` for a repository on csCMake's ``src-short``
    layout (checked when it is built). ``checks``: its quality checks, ``(Check.TIDY, Check.COVERAGE, Check.SANITIZE)``
    or some: each must run, so the project must have it.
    """

    configurations: tuple[Configuration, ...]
    order: BuildOrder
    folders: BuildFolders
    checks: tuple[Check, ...]

    def __init__(
        self,
        *configurations: Configuration,
        order: BuildOrder = BuildOrder.BY_PHASE,
        folders: BuildFolders = BuildFolders.LONG,
        checks: Sequence[Check] = (),
    ) -> None:
        if not configurations:
            raise ValueError("CsCMake() names no configuration")
        object.__setattr__(self, "configurations", tuple(dict.fromkeys(configurations)))
        object.__setattr__(self, "order", order)
        object.__setattr__(self, "folders", folders)
        object.__setattr__(self, "checks", tuple(c for c in Check if c in checks))

    @property
    def name(self) -> str:
        return "csCMake"

    @property
    def requires(self) -> tuple[PurePosixPath, ...]:
        return (FOLDER,)

    def step(
        self, *, id: str, source: BuildSource, variant: Variant, needs: tuple[str, ...], tags: frozenset[str]
    ) -> CsCMakeBuild:
        return build(
            id=id,
            source=source,
            variant=variant,
            configurations=self.configurations,
            needs=needs,
            tags=tags,
            order=self.order,
            folders=self.folders,
        )
