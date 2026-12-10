import json
from pathlib import Path

from csorchestrator.domain.platform import (
    Architecture,
    ArchitectureVariant,
    Compiler,
    CompilerVersion,
    Generator,
    Host,
    OsVersion,
)
from csorchestrator.toolbox.host_probe import (
    CLANG_CL_COMPONENT,
    DEVICE_MODEL,
    OS_RELEASE,
    TEGRA_RELEASE,
    Probing,
    probe,
)

UBUNTU_22 = 'NAME="Ubuntu"\nID=ubuntu\nVERSION_ID="22.04"\n'


def _probing(
    system: str = "linux",
    machine: str = "x86_64",
    files: dict[Path, str] | None = None,
    programs: tuple[str, ...] = ("gcc", "g++", "clang", "clang++", "ninja"),
    outputs: dict[str, str] | None = None,
    mac_version: str = "",
) -> Probing:
    """A machine: its files, the programs on its PATH, the output of the commands it runs (by their first two
    words)."""
    files = files or {}
    outputs = outputs or {"ninja --version": "1.11.1\n"}

    def run(args: list[str]) -> str | None:
        key = " ".join(args[:2]) if "vswhere" not in args[0] else " ".join(args[-3:-2])
        return outputs.get(key)

    return Probing(
        system=system,
        machine=machine,
        mac_version=mac_version,
        read=files.get,
        which=lambda name: f"/usr/bin/{name}" if name in programs else None,
        run=run,
    )


def test_an_ubuntu_x64() -> None:
    host = probe(_probing(files={OS_RELEASE: UBUNTU_22}))
    assert (host.host, host.os_version, host.architecture, host.architecture_variant) == (
        Host.LINUX,
        OsVersion.UBUNTU_22_04,
        Architecture.X64,
        ArchitectureVariant.GENERIC,
    )
    assert host.compilers == {Compiler.GCC, Compiler.CLANG}
    assert host.generators == {Generator.NINJA, Generator.NINJA_MULTI_CONFIG}


def test_a_jetson_orin_by_its_model() -> None:
    model = "NVIDIA Jetson Orin Nano Engineering Reference Developer Kit Super\x00"
    host = probe(_probing(machine="aarch64", files={OS_RELEASE: UBUNTU_22, DEVICE_MODEL: model}))
    assert (host.architecture, host.architecture_variant) == (Architecture.ARM64, ArchitectureVariant.ORIN)


def test_a_jetson_orin_by_its_l4t_release() -> None:
    tegra = "# R36 (release), REVISION: 4.3, GCID: 38968081, BOARD: generic, EABI: aarch64\n"
    host = probe(_probing(machine="aarch64", files={OS_RELEASE: UBUNTU_22, TEGRA_RELEASE: tegra}))
    assert host.architecture_variant is ArchitectureVariant.ORIN


def test_another_arm64_board_is_generic() -> None:
    host = probe(_probing(machine="aarch64", files={OS_RELEASE: UBUNTU_22, DEVICE_MODEL: "Raspberry Pi 5\x00"}))
    assert host.architecture_variant is ArchitectureVariant.GENERIC


def test_an_os_cscmake_does_not_know_and_what_is_missing() -> None:
    debian = 'ID=debian\nVERSION_ID="12"\n'
    host = probe(_probing(files={OS_RELEASE: debian}, programs=("gcc", "g++", "clang", "ninja")))
    assert host.os_version is None
    assert host.compilers == {Compiler.GCC}  # no clang++: no clang


def test_an_old_ninja_has_no_multi_config() -> None:
    host = probe(_probing(files={OS_RELEASE: UBUNTU_22}, outputs={"ninja --version": "1.8.2\n"}))
    assert host.generators == {Generator.NINJA}


def test_a_mac_with_xcode_and_without() -> None:
    xcode = {"xcode-select -p": "/Applications/Xcode.app/Contents/Developer\n", "ninja --version": "1.12.1\n"}
    tools_only = {"xcode-select -p": "/Library/Developer/CommandLineTools\n", "ninja --version": "1.12.1\n"}
    programs = ("clang", "ninja", "xcodebuild")
    with_xcode = probe(_probing("darwin", "arm64", programs=programs, outputs=xcode, mac_version="15.6.1"))
    assert (with_xcode.host, with_xcode.os_version) == (Host.MACOS, OsVersion.MACOS_15)
    assert with_xcode.compilers == {Compiler.APPLE_CLANG} and Generator.XCODE in with_xcode.generators
    without = probe(_probing("darwin", "arm64", programs=programs, outputs=tools_only, mac_version="26.1"))
    assert without.os_version is OsVersion.MACOS_26 and Generator.XCODE not in without.generators


def test_windows_by_its_visual_studios() -> None:
    vs2022 = {"instanceId": "a", "installationVersion": "17.14.5"}
    vs2026 = {"instanceId": "b", "installationVersion": "18.0.1"}
    outputs = {
        "Microsoft.VisualStudio.Component.VC.Tools.x86.x64": json.dumps([vs2022, vs2026]),
        CLANG_CL_COMPONENT: json.dumps([vs2022]),
        "ninja --version": "1.12.1\n",
    }
    host = probe(_probing("win32", "AMD64", outputs=outputs, programs=("ninja",)))
    assert (host.host, host.os_version) == (Host.WINDOWS, OsVersion.WINDOWS_10)
    assert host.compilers == {Compiler.MSVC, Compiler.MSVC_CLANG}
    assert host.compiler_versions == {CompilerVersion.DEFAULT, CompilerVersion.MSVC_2022, CompilerVersion.MSVC_2026}
    assert {Generator.VISUAL_STUDIO_2022, Generator.VISUAL_STUDIO_2026} <= host.generators


def test_windows_without_visual_studio() -> None:
    host = probe(_probing("win32", "AMD64", outputs={}, programs=()))
    assert host.compilers == frozenset() and host.generators == frozenset()
