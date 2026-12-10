"""The platform of this host (plan S4b): what ``domain.host`` matches a recipe's variants against.

- the system and its version: ``/etc/os-release`` on Linux (Ubuntu), the macOS major version, Windows (csCMake's
  ``v10``: 10 and 11);
- the architecture, and the machine: a Jetson Orin from ``/proc/device-tree/model`` (``NVIDIA Jetson Orin ...``),
  else L4T r36 in ``/etc/nv_tegra_release`` (JetPack 6: Orin only);
- the compilers and generators installed: on PATH (gcc / g++, clang / clang++, ninja: 1.10 or newer for Ninja
  Multi-Config); macOS: Apple Clang from the command-line tools, the Xcode generator only with Xcode itself
  (``xcode-select -p`` inside an ``.app``); Windows: Visual Studio by ``vswhere`` (MSVC by version, clang-cl when its
  component is installed).

What the probe reads goes through ``Probing`` (``LOCAL``: this machine), faked by the tests."""

import json
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from csorchestrator.domain.host import HostPlatform
from csorchestrator.domain.platform import (
    Architecture,
    ArchitectureVariant,
    Compiler,
    CompilerVersion,
    Generator,
    Host,
    OsVersion,
)

OS_RELEASE = Path("/etc/os-release")
DEVICE_MODEL = Path("/proc/device-tree/model")
TEGRA_RELEASE = Path("/etc/nv_tegra_release")
VSWHERE = Path("C:/Program Files (x86)/Microsoft Visual Studio/Installer/vswhere.exe")
CLANG_CL_COMPONENT = "Microsoft.VisualStudio.Component.VC.Llvm.Clang"
NINJA_MULTI_CONFIG_SINCE = (1, 10)

_VISUAL_STUDIO = {  # vswhere's major version: the MSVC of csCMake's Ninja variants, its generator
    "17": (CompilerVersion.MSVC_2022, Generator.VISUAL_STUDIO_2022),
    "18": (CompilerVersion.MSVC_2026, Generator.VISUAL_STUDIO_2026),
}
_MACHINES = {
    "x86_64": Architecture.X64,
    "amd64": Architecture.X64,
    "arm64": Architecture.ARM64,
    "aarch64": Architecture.ARM64,
}
_TOOLS = {Compiler.GCC: ("gcc", "g++"), Compiler.CLANG: ("clang", "clang++")}
"""The programs of a compiler on Linux: C and C++."""


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _run(args: list[str]) -> str | None:
    """The standard output of ``args``; ``None`` when it cannot run or fails."""
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


@dataclass(frozen=True)
class Probing:
    """What the probe reads of a machine."""

    system: str = field(default_factory=lambda: sys.platform)
    machine: str = field(default_factory=platform.machine)
    mac_version: str = field(default_factory=lambda: platform.mac_ver()[0])
    read: Callable[[Path], str | None] = _read
    which: Callable[[str], str | None] = shutil.which
    run: Callable[[list[str]], str | None] = _run


def probe(probing: Probing | None = None) -> HostPlatform:
    """This host's platform (``probing``: the machine read, by default this one)."""
    p = probing or Probing()
    architecture = _MACHINES.get(p.machine.lower(), Architecture.X64)
    match p.system:
        case "darwin":
            return _macos(p, architecture)
        case "win32":
            return _windows(p, architecture)
        case _:
            return _linux(p, architecture)


def _linux(p: Probing, architecture: Architecture) -> HostPlatform:
    release = dict(_key_values(p.read(OS_RELEASE) or ""))
    known = {v.value: v for v in OsVersion}
    os_version = known.get(f"{release.get('ID', '')}{release.get('VERSION_ID', '')}")
    found = frozenset(c for c, tools in _TOOLS.items() if all(p.which(t) for t in tools))
    return HostPlatform(
        host=Host.LINUX,
        os_version=os_version,
        architecture=architecture,
        architecture_variant=_machine(p) if architecture is Architecture.ARM64 else ArchitectureVariant.GENERIC,
        compilers=found,
        generators=_ninja(p),
    )


def _key_values(text: str) -> list[tuple[str, str]]:
    """The ``KEY=value`` lines of an os-release file, quotes removed."""
    pairs = (line.split("=", 1) for line in text.splitlines() if "=" in line)
    return [(k.strip(), v.strip().strip('"')) for k, v in pairs]


def _machine(p: Probing) -> ArchitectureVariant:
    model = (p.read(DEVICE_MODEL) or "").replace("\x00", "")
    if "Jetson" in model and "Orin" in model:
        return ArchitectureVariant.ORIN
    if (p.read(TEGRA_RELEASE) or "").startswith("# R36"):  # JetPack 6, Orin only
        return ArchitectureVariant.ORIN
    return ArchitectureVariant.GENERIC


def _ninja(p: Probing) -> frozenset[Generator]:
    """Ninja, and Ninja Multi-Config with a Ninja new enough."""
    if not p.which("ninja"):
        return frozenset()
    version = tuple(int(x) for x in (p.run(["ninja", "--version"]) or "0").strip().split(".")[:2] if x.isdigit())
    multi = (Generator.NINJA_MULTI_CONFIG,) if version >= NINJA_MULTI_CONFIG_SINCE else ()
    return frozenset({Generator.NINJA, *multi})


def _macos(p: Probing, architecture: Architecture) -> HostPlatform:
    known = {v.value: v for v in OsVersion}
    developer = (p.run(["xcode-select", "-p"]) or "").strip()
    xcode = (Generator.XCODE,) if ".app/" in developer and p.which("xcodebuild") else ()
    return HostPlatform(
        host=Host.MACOS,
        os_version=known.get("macos" + p.mac_version.split(".")[0]),
        architecture=architecture,
        compilers=frozenset({Compiler.APPLE_CLANG}) if developer and p.which("clang") else frozenset(),
        generators=_ninja(p) | frozenset(xcode),
    )


def _windows(p: Probing, architecture: Architecture) -> HostPlatform:
    compilers: set[Compiler] = set()
    versions: set[CompilerVersion] = {CompilerVersion.DEFAULT}
    generators: set[Generator] = set(_ninja(p))
    installed = _visual_studios(p)
    for major, components in installed:
        if major in _VISUAL_STUDIO:
            version, generator = _VISUAL_STUDIO[major]
            versions.add(version)
            generators.add(generator)
            compilers.add(Compiler.MSVC)
            if CLANG_CL_COMPONENT in components:
                compilers.add(Compiler.MSVC_CLANG)
    return HostPlatform(
        host=Host.WINDOWS,
        os_version=OsVersion.WINDOWS_10,
        architecture=architecture,
        compilers=frozenset(compilers),
        compiler_versions=frozenset(versions),
        generators=frozenset(generators),
    )


def _visual_studios(p: Probing) -> list[tuple[str, frozenset[str]]]:
    """The Visual Studio installations with the C++ tools: major version, whether clang-cl is installed."""
    found = []
    every = _vswhere(p, ["-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64"])
    with_clang = {i.get("instanceId") for i in _vswhere(p, ["-requires", CLANG_CL_COMPONENT])}
    for install in every:
        major = str(install.get("installationVersion", "")).split(".")[0]
        components = frozenset({CLANG_CL_COMPONENT}) if install.get("instanceId") in with_clang else frozenset()
        found.append((major, components))
    return found


def _vswhere(p: Probing, requires: list[str]) -> list[dict[str, object]]:
    out = p.run([str(VSWHERE), "-products", "*", *requires, "-format", "json"])
    try:
        parsed = json.loads(out) if out else []
    except json.JSONDecodeError:
        return []
    return [i for i in parsed if isinstance(i, dict)] if isinstance(parsed, list) else []
