"""The page of a GitHub release: what to download, then what it holds."""

from enum import Enum

import pytest

from csorchestrator.ci.release_notes import NAMES, release_notes
from csorchestrator.domain import platform
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.platform import (
    Architecture,
    ArchitectureVariant,
    CompilerVersion,
)
from csorchestrator.domain.release import Built, DeploymentBuilt, Expected, Manifest, Record, Where
from csorchestrator.domain.scope import Variant
from csorchestrator.toolbox import cscmake

RELEASE, DEBUG = Configuration("release"), Configuration("debug")
REPOSITORY = "https://github.com/org/viewer"
BUILT = Built(Where.GITHUB, "2026-12-14T10:00:00+00:00", "1.0.0")


def _manifest(
    variants: tuple[Variant, ...],
    deployments: tuple[str, ...] = ("app",),
    configurations: tuple[Configuration, ...] = (RELEASE,),
) -> Manifest:
    names = tuple(v.name for v in variants)
    platforms = {v.name: v.platform for v in variants if v.platform is not None}
    expected = Expected("viewer", "1.2.0-rc1", {}, names, {}, platforms, {}, dict.fromkeys(deployments, "viewer"))
    records = {}
    for v in names:
        made = {d: tuple(DeploymentBuilt(c, f"{d}-{c.name}-{v}.zip", "0") for c in configurations) for d in deployments}
        records[v] = Record("viewer", "1.2.0-rc1", v, BUILT, {}, {}, made)
    return Manifest(Where.GITHUB, expected, records)


def _link(text: str, file: str) -> str:
    return f"[{text}]({REPOSITORY}/releases/download/v1.2.0-rc1/{file}.zip)"


def test_the_first_build_for_each_machine_then_the_others() -> None:
    notes = release_notes(_manifest(cscmake.default_variants()), REPOSITORY)
    download, contents = notes.split("\n\n## Contents\n\n")
    title, small, others = download.split("\n\n", 2)
    ubuntu = [
        f"| Ubuntu {v} | "
        + _link("x64", f"app-release-csv1-linux-ubuntu{v}-x64-generic-gcc-default-ninjamulticonfig")
        + " · "
        + _link("arm64", f"app-release-csv1-linux-ubuntu{v}-arm64-generic-gcc-default-ninja")
        + " |"
        for v in ("22.04", "24.04", "26.04")
    ]
    macos = [
        f"| macOS {v} | "
        + _link("Apple Silicon", f"app-release-csv1-macos-macos{v}-arm64-generic-appleclang-default-ninjamulticonfig")
        + " |"
        for v in (15, 26)
    ]
    windows = _link("x64", "app-release-csv1-windows-v10-x64-generic-msvc-default-msvc2022")
    assert title == "## Download"
    assert small.split("\n") == [
        "| System | Download |",
        "| --- | --- |",
        f"| Windows 10 / 11 | {windows} |",
        *ubuntu,
        *macos,
    ]
    assert others.startswith("<details><summary>The same, by the other compilers and generators</summary>")
    assert "| Windows 10 / 11 | x64 | clang-cl, Visual Studio 2026 | [download](" in others
    assert "| Ubuntu 24.04 | arm64 | Clang, Ninja | [download](" in others
    assert "| macOS 15 | Apple Silicon | Apple Clang, Xcode | [download](" in others
    assert download.count(REPOSITORY) == 20 and contents.startswith("| Deployment |") and notes.endswith("\n")


def test_several_deployments_and_configurations_an_orin_and_a_name() -> None:
    orin, named = cscmake.orin_variants()[0], Variant("mine")
    notes = release_notes(_manifest((named, orin), ("app", "tool"), (DEBUG, RELEASE)), REPOSITORY)
    assert "### app\n\n| System |" in notes and "### tool\n\n| System |" in notes
    both = " · ".join(_link(f"Jetson Orin ({c})", f"app-{c}-{orin.name}") for c in ("debug", "release"))
    assert f"| Ubuntu 22.04 | {both} |" in notes and "| mine |  |  | [download (debug)](" in notes


def test_nothing_to_download() -> None:
    assert release_notes(_manifest(cscmake.default_variants(), ()), REPOSITORY).startswith("## Contents\n")


@pytest.mark.parametrize(
    "of",
    [platform.OsVersion, Architecture, ArchitectureVariant, platform.Compiler, CompilerVersion, platform.Generator],
)
def test_every_platform_has_a_name(of: type[Enum]) -> None:
    assert {m for m in of if m not in NAMES} <= {ArchitectureVariant.GENERIC, CompilerVersion.DEFAULT}
