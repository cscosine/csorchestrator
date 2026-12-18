"""What a repository needs of the system (plan S5): said in the recipe (``Repo.system``), recorded in the release with
each package, so that its consumers have it too. Packages of Ubuntu (``apt``), by name; software no package manager
gives at the version needed (``SystemSoftware``: CUDA), by the project's own scripts.

A need says what it is for as data (``On``), matched against the variant that is built: a clang
consumer of a package built by gcc needs clang's OpenMP runtime, whatever the package was built with.

What the providers of a variant need is known from their manifests alone (``providing.resolve``): the system step
(``domain.system_step``) says what is missing before anything else runs. On a runner the provide command writes it
beside the packages (``SYSTEM_FILE`` of ``libs/<variant>``), for the command that installs it.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import PurePosixPath
from typing import Any, assert_never

from csorchestrator.domain.platform import Architecture, ArchitectureVariant, Compiler, Host, OsVersion, Platform
from csorchestrator.domain.workspace import Area

SYSTEM_FILE = ".csOrchestratorSystem"
_APT_NAME = re.compile(r"[a-z0-9][a-z0-9+.-]*[a-z0-9+]")
"""Debian's names; not one that ends with ``-``, which apt-get reads as a package to remove."""


_PLAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
"""The name and the version of a software: in the name of a file."""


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
class Scripts:
    """How one system has a software: bash on Linux and macOS (``set -euo pipefail``), PowerShell on Windows
    (``$ErrorActionPreference = "Stop"``)."""

    check: str
    """Ends with 0 when the software is there, at the version needed and complete. Its last line says what it found:
    it is in the message when something is missing. It changes nothing: it runs on a developer's machine too, at every
    run."""
    install: str
    """Installs it. Run again after a failure (a download), so it starts from whatever the last time left; what it has
    to ask the system for, it asks itself (``sudo``). Whether it worked is the check's to say."""


@dataclass(frozen=True)
class SystemSoftware:
    """Software of the system at one version, with the scripts of each system that has it; on another one it is not
    needed."""

    name: str
    version: str
    linux: Scripts | None = None
    windows: Scripts | None = None
    macos: Scripts | None = None

    def on(self, host: Host) -> Scripts | None:
        match host:
            case Host.LINUX:
                return self.linux
            case Host.WINDOWS:
                return self.windows
            case Host.MACOS:
                return self.macos
            case _:  # pragma: no cover - mypy proves every host is matched
                assert_never(host)

    def problem(self) -> str | None:
        """Why it cannot be used; ``None``: it can."""
        wrong = next((text for text in (self.name, self.version) if _PLAIN.fullmatch(text) is None), None)
        if wrong is not None:
            return f"{wrong!r} is not a name or a version of a software: letters, digits and . _ + -"
        scripts = [found for host in Host if (found := self.on(host)) is not None]
        if not scripts:
            return f"{self.name}: no scripts, of any system"
        if any(not text.strip() for found in scripts for text in (found.check, found.install)):
            return f"{self.name}: an empty script"
        return None


@dataclass(frozen=True)
class SystemNeed:
    """Packages of Ubuntu (``apt``), by their exact names, and ``software``; the builds that need them (``when``)."""

    apt: tuple[str, ...] = ()
    when: On = ANY
    software: tuple[SystemSoftware, ...] = ()


@dataclass(frozen=True)
class SystemPackage:
    """A package of the system a variant needs, and who needs it (``csCore``, ``qt6 of csqt6 6.11.1``)."""

    name: str
    by: str

    def describe(self) -> str:
        return f"{self.name} ({self.by})"


@dataclass(frozen=True)
class NeededSoftware:
    """A software a variant needs, with the scripts of its system, and who needs it."""

    name: str
    version: str
    host: Host
    scripts: Scripts
    by: str

    @property
    def title(self) -> str:
        return f"{self.name} {self.version}"

    def describe(self) -> str:
        return f"{self.title} ({self.by})"


@dataclass(frozen=True)
class Needed:
    """What a variant needs of the system."""

    apt: tuple[SystemPackage, ...] = ()
    software: tuple[NeededSoftware, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.apt or self.software)

    def __add__(self, other: "Needed") -> "Needed":
        """Both, each thing by its first need."""
        software: dict[tuple[str, str, Host], NeededSoftware] = {}
        for found in (*self.software, *other.software):
            software.setdefault((found.name, found.version, found.host), found)
        return Needed(each_once((*self.apt, *other.apt)), tuple(software.values()))

    def clashes(self) -> tuple[tuple[NeededSoftware, NeededSoftware], ...]:
        """The software needed at two versions: a build finds one."""
        first: dict[tuple[str, Host], NeededSoftware] = {}
        for found in self.software:
            first.setdefault((found.name, found.host), found)
        pairs = ((first[s.name, s.host], s) for s in self.software)
        return tuple((one, other) for one, other in pairs if one.version != other.version)


def needed_by(needs: Iterable[SystemNeed], platform: Platform | None, by: str) -> Needed:
    """What a build of ``platform`` needs of ``needs``."""
    found = Needed()
    if platform is None:
        return found
    for need in needs:
        if need.when.matches(platform):
            apt = need.apt if platform.host is Host.LINUX else ()
            software = ((s, scripts) for s in need.software if (scripts := s.on(platform.host)) is not None)
            found += Needed(
                tuple(SystemPackage(name, by) for name in apt),
                tuple(NeededSoftware(s.name, s.version, platform.host, scripts, by) for s, scripts in software),
            )
    return found


def not_on_a_clean_machine(who: str, needed: Needed) -> str:
    """The message for what needs software: a clean machine gets packages of the system only."""
    names = ", ".join(s.describe() for s in needed.software)
    return f"{who}: it needs {names}, and a clean machine has no software but packages of the system"


def each_once(packages: Iterable[SystemPackage]) -> tuple[SystemPackage, ...]:
    """Each package by its first need, in the order given."""
    found: dict[str, SystemPackage] = {}
    for package in packages:
        found.setdefault(package.name, package)
    return tuple(found.values())


def system_file(variant: str) -> PurePosixPath:
    """Where what the providers of ``variant`` need is written, in the workspace."""
    return Area.LIBS.folder / variant / SYSTEM_FILE


def needed_data(needed: Needed) -> dict[str, Any]:
    return {
        "apt": {p.name: p.by for p in needed.apt},
        "software": [needed_software_data(s) for s in needed.software],
    }


def needed_from_data(data: object) -> Needed | None:
    """What ``needed_data`` says; ``None``: not that."""
    if not isinstance(data, Mapping):
        return None
    apt, software = data.get("apt", {}), data.get("software", [])
    if not isinstance(apt, Mapping) or not isinstance(software, list):
        return None
    if not all(isinstance(name, str) and is_apt_name(name) and isinstance(by, str) for name, by in apt.items()):
        return None
    found = [needed_software_from_data(s) for s in software]
    if None in found:
        return None
    return Needed(tuple(SystemPackage(name, by) for name, by in apt.items()), tuple(s for s in found if s is not None))


def needed_software_data(software: NeededSoftware) -> dict[str, Any]:
    said = {"name": software.name, "version": software.version, "by": software.by, "host": software.host.value}
    return {**said, **scripts_data(software.scripts)}


def needed_software_from_data(data: object) -> NeededSoftware | None:
    scripts = scripts_from_data(data)
    if not isinstance(data, Mapping) or scripts is None:
        return None
    name, version, by, host = (data.get(key) for key in ("name", "version", "by", "host"))
    if not (isinstance(name, str) and isinstance(version, str) and isinstance(by, str)):
        return None
    if _PLAIN.fullmatch(name) is None or _PLAIN.fullmatch(version) is None or host not in {h.value for h in Host}:
        return None
    return NeededSoftware(name, version, Host(host), scripts, by)


def scripts_data(scripts: Scripts) -> dict[str, list[str]]:
    """Each script as its lines: to be read in a manifest and in a workflow."""
    return {"check": scripts.check.strip().splitlines(), "install": scripts.install.strip().splitlines()}


def scripts_from_data(data: object) -> Scripts | None:
    """The scripts of ``scripts_data``; ``None``: not that."""
    texts = []
    for key in ("check", "install"):
        lines = data.get(key) if isinstance(data, Mapping) else None
        if not isinstance(lines, list) or not lines or not all(isinstance(line, str) for line in lines):
            return None
        texts.append("\n".join(lines))
    return Scripts(*texts)
