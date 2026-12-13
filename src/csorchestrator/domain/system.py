"""The packages of the system a repository needs (plan S5): said in the recipe (``Repo.system``), recorded in the
release with each package, so that its consumers have them too.

A need says what it is for as data (``On``), matched against the variant that is built: a clang
consumer of a package built by gcc needs clang's OpenMP runtime, whatever the package was built with. Ubuntu's (``apt``)
only.

What the providers of a variant need is known from their manifests alone (``providing.resolve``): the system step
(``domain.system_step``) says what is missing before anything else runs. On a runner the provide command writes it
beside the packages (``SYSTEM_FILE`` of ``libs/<variant>``), for the command that installs it.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import PurePosixPath
from typing import Any

from csorchestrator.domain.platform import Architecture, ArchitectureVariant, Compiler, Host, OsVersion, Platform
from csorchestrator.domain.workspace import Area

SYSTEM_FILE = ".csOrchestratorSystem"
_APT_NAME = re.compile(r"[a-z0-9][a-z0-9+.-]*[a-z0-9+]")
"""Debian's names; not one that ends with ``-``, which apt-get reads as a package to remove."""


def is_apt_name(name: str) -> bool:
    return _APT_NAME.fullmatch(name) is not None


class OnField(StrEnum):
    """The fields of ``On``, as in a manifest."""

    OS_VERSION = "os_version"
    ARCHITECTURE = "architecture"
    ARCHITECTURE_VARIANT = "architecture_variant"
    COMPILER = "compiler"


@dataclass(frozen=True)
class On:
    """The builds something is for, by their platform: every field said holds (a field not said: any), each by one of
    its values: ``On(compiler=Compiler.CLANG, os_version=(OsVersion.UBUNTU_22_04, OsVersion.UBUNTU_24_04))`` is clang
    on one of the two. Either of two conditions: say what is needed twice, once with each."""

    os_version: OsVersion | tuple[OsVersion, ...] = ()
    architecture: Architecture | tuple[Architecture, ...] = ()
    architecture_variant: ArchitectureVariant | tuple[ArchitectureVariant, ...] = ()
    compiler: Compiler | tuple[Compiler, ...] = ()

    def __post_init__(self) -> None:
        for field in OnField:  # one value or several, the same thing
            said = getattr(self, field.value)
            object.__setattr__(self, field.value, said if isinstance(said, tuple) else (said,))

    def values(self) -> dict[OnField, tuple[Enum, ...]]:
        """The fields said, each with its values."""
        return {field: said for field in OnField if (said := getattr(self, field.value))}

    def matches(self, platform: Platform) -> bool:
        return all(getattr(platform, field.value) in values for field, values in self.values().items())


ANY = On()


@dataclass(frozen=True)
class SystemNeed:
    """Packages of Ubuntu (``apt``), by their exact names, and the builds that need them (``when``)."""

    apt: tuple[str, ...]
    when: On = ANY

    def applies(self, platform: Platform | None) -> bool:
        return platform is not None and platform.host is Host.LINUX and self.when.matches(platform)


@dataclass(frozen=True)
class SystemPackage:
    """A package of the system a variant needs, and who needs it (``csCore``, ``qt6 of csqt6 6.11.1``)."""

    name: str
    by: str

    def describe(self) -> str:
        return f"{self.name} ({self.by})"


def needed_by(needs: Iterable[SystemNeed], platform: Platform | None, by: str) -> tuple[SystemPackage, ...]:
    """The packages of ``needs`` a build of ``platform`` needs."""
    return tuple(SystemPackage(name, by) for need in needs if need.applies(platform) for name in need.apt)


def each_once(packages: Iterable[SystemPackage]) -> tuple[SystemPackage, ...]:
    """Each package by its first need, in the order given."""
    found: dict[str, SystemPackage] = {}
    for package in packages:
        found.setdefault(package.name, package)
    return tuple(found.values())


def system_file(variant: str) -> PurePosixPath:
    """Where what the providers of ``variant`` need is written, in the workspace."""
    return Area.LIBS.folder / variant / SYSTEM_FILE


def packages_data(packages: Sequence[SystemPackage]) -> dict[str, Any]:
    return {"apt": {p.name: p.by for p in packages}}


def packages_from_data(data: object) -> tuple[SystemPackage, ...] | None:
    """The packages of ``packages_data``; ``None``: not that."""
    apt = data.get("apt") if isinstance(data, Mapping) else None
    if not isinstance(apt, Mapping) or not all(
        isinstance(name, str) and is_apt_name(name) and isinstance(by, str) for name, by in apt.items()
    ):
        return None
    return tuple(SystemPackage(name, by) for name, by in apt.items())
