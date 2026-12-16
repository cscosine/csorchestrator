"""The notes of a GitHub release (Markdown): first what to download to run it, then what it holds.

The download table is for who uses the application: a row per system, a link per architecture, each to one build, the
first of the recipe's variants for it. The builds by the other compilers and generators are folded below. A release
without deployments has no table: its archives are for the projects that build on it."""

from collections.abc import Iterator, Mapping
from enum import Enum

from csorchestrator.ci.summary import contents_text, table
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
from csorchestrator.domain.providing import release_url
from csorchestrator.domain.release import DeploymentBuilt, Manifest

NAMES: Mapping[Enum, str] = {
    OsVersion.UBUNTU_22_04: "Ubuntu 22.04",
    OsVersion.UBUNTU_24_04: "Ubuntu 24.04",
    OsVersion.UBUNTU_26_04: "Ubuntu 26.04",
    OsVersion.MACOS_15: "macOS 15",
    OsVersion.MACOS_26: "macOS 26",
    OsVersion.WINDOWS_10: "Windows 10 / 11",
    Architecture.X64: "x64",
    Architecture.ARM64: "arm64",
    ArchitectureVariant.ORIN: "Jetson Orin",
    Compiler.GCC: "gcc",
    Compiler.CLANG: "Clang",
    Compiler.APPLE_CLANG: "Apple Clang",
    Compiler.MSVC: "MSVC",
    Compiler.MSVC_CLANG: "clang-cl",
    CompilerVersion.MSVC_2022: "2022",
    CompilerVersion.MSVC_2026: "2026",
    Generator.NINJA: "Ninja",
    Generator.NINJA_MULTI_CONFIG: "Ninja Multi-Config",
    Generator.VISUAL_STUDIO_2022: "Visual Studio 2022",
    Generator.VISUAL_STUDIO_2026: "Visual Studio 2026",
    Generator.XCODE: "Xcode",
}
"""For a person; the sets' other members, the usual ones, are not said (``generic``, ``default``)."""
HOSTS = (Host.WINDOWS, Host.LINUX, Host.MACOS)
"""In the order of the rows."""


def release_notes(manifest: Manifest, repository: str) -> str:
    """``repository``: the address of the one whose release it is. It ends with a newline."""
    return "\n\n".join((*_downloads(manifest, repository), "## Contents", contents_text(manifest)))


def _downloads(manifest: Manifest, repository: str) -> Iterator[str]:
    host, _, project = repository.rpartition("/")

    def links(text: str, builds: tuple[DeploymentBuilt, ...]) -> str:
        """A link per configuration, named when there are more."""
        return " · ".join(
            f"[{text} ({b.configuration.name})]({url})" if len(builds) > 1 else f"[{text}]({url})"
            for b in builds
            for url in [release_url(host, project, manifest.version, b.archive)]
        )

    if manifest.expected.deployments:
        yield "## Download"
    for name in manifest.expected.deployments:
        if len(manifest.expected.deployments) > 1:
            yield f"### {name}"
        first: dict[str, dict[str, str]] = {}  # system -> architecture -> links
        others = []
        for variant, platform in _variants(manifest):
            builds = manifest.variants[variant].deployments.get(name, ())
            if not builds:
                continue
            if platform is None:  # only a name: nothing else to say of it
                others.append((variant, "", "", links("download", builds)))
                continue
            system, machine = NAMES[platform.os_version], _machine(platform)
            row = first.setdefault(system, {})
            if machine not in row:
                row[machine] = links(machine, builds)
            else:
                others.append((system, machine, _built_with(platform), links("download", builds)))
        if first:
            yield table(("System", "Download"), [(system, " · ".join(row.values())) for system, row in first.items()])
        if others:
            rows = table(("System", "Machine", "Built with", "Download"), others)
            title = "The same, by the other compilers and generators" if first else "Every build"
            yield f"<details><summary>{title}</summary>\n\n{rows}\n\n</details>"


def _variants(manifest: Manifest) -> list[tuple[str, Platform | None]]:
    """Those built, system by system, each system's in the recipe's order."""
    platforms = manifest.expected.platforms
    found = [(v, platforms.get(v)) for v in manifest.expected.variants if v in manifest.variants]
    return sorted(found, key=lambda each: HOSTS.index(each[1].host) if each[1] is not None else len(HOSTS))


def _machine(platform: Platform) -> str:
    if platform.architecture_variant is not ArchitectureVariant.GENERIC:
        return NAMES[platform.architecture_variant]
    if platform.host is Host.MACOS and platform.architecture is Architecture.ARM64:
        return "Apple Silicon"
    return NAMES[platform.architecture]


def _built_with(platform: Platform) -> str:
    version = NAMES.get(platform.compiler_version)
    compiler = NAMES[platform.compiler] + (f" {version}" if version else "")
    return f"{compiler}, {NAMES[platform.generator]}"
