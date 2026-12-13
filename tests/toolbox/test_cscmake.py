from csorchestrator.domain.cscmake_build import THE_PROJECT
from csorchestrator.domain.platform import (
    Architecture,
    Compiler,
    CompilerVersion,
    Generator,
    Host,
    OsVersion,
)
from csorchestrator.domain.scope import PerVariant
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG


def test_a_variant_is_named_by_its_csv1_id() -> None:
    linux = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
    assert linux.name == "csv1-linux-ubuntu24.04-x64-generic-gcc-default-ninja"
    assert linux.platform is not None and linux.platform.compiler is Compiler.GCC
    windows = cscmake.variant(
        Host.WINDOWS,
        OsVersion.WINDOWS_10,
        Architecture.X64,
        Compiler.MSVC,
        Generator.VISUAL_STUDIO_2026,
        compiler_version=CompilerVersion.MSVC_2026,
    )
    assert windows.name == "csv1-windows-v10-x64-generic-msvc-msvc_2026_18-msvc2026"


def test_the_short_names_are_cscmakes() -> None:
    """``CSCMAKE_CSV1_SUB_DIR_SHORT`` of csCMake's presets."""
    names = {
        "csv1-linux-ubuntu22.04-x64-generic-gcc-default-ninjamulticonfig": "v1lu22.04x64ggdnm",
        "csv1-linux-ubuntu26.04-arm64-generic-clang-default-ninja": "v1lu26.04a64gcdn",
        "csv1-linux-ubuntu24.04-arm64-orin-gcc-default-ninja": "v1lu24.04a64ogdn",
        "csv1-windows-v10-x64-generic-msvc-default-msvc2022": "v1wv10x64gmdms22",
        "csv1-windows-v10-x64-generic-msvcclang-default-msvc2026": "v1wv10x64gmcdms26",
        "csv1-macos-macos15-arm64-generic-appleclang-default-ninjamulticonfig": "v1mm15a64gacdnm",
        "csv1-macos-macos26-arm64-generic-appleclang-default-xcode": "v1mm26a64gacdxc",
    }
    every = [v for v in (*cscmake.default_variants(), *cscmake.orin_variants()) if v.platform is not None]
    found = {v.name: cscmake.short_name(v.platform) for v in every if v.platform is not None}
    assert {name: found[name] for name in names} == names
    assert len(set(found.values())) == len(found)
    ninja = cscmake.variant(
        Host.WINDOWS,
        OsVersion.WINDOWS_10,
        Architecture.X64,
        Compiler.MSVC,
        Generator.NINJA,
        compiler_version=CompilerVersion.MSVC_2022,
    )
    assert ninja.platform is not None and cscmake.short_name(ninja.platform) == "v1wv10x64gm22n"


def test_the_presets_of_a_configuration() -> None:
    ninja = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_22_04, Architecture.ARM64, Compiler.CLANG, Generator.NINJA)
    presets = cscmake.presets(ninja, DEBUG)
    v = ninja.name
    assert (presets.configure, presets.build, presets.install, presets.test) == (
        f"{v}-debug",
        f"build-{v}-debug",
        f"install-{v}-debug",
        f"test-{v}-debug",
    )
    multi = cscmake.variant(Host.MACOS, OsVersion.MACOS_15, Architecture.ARM64, Compiler.APPLE_CLANG, Generator.XCODE)
    assert cscmake.presets(multi, DEBUG).configure == multi.name  # one configure for every configuration


def test_a_build() -> None:
    linux = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
    build = cscmake.build(
        id="build/app", source=THE_PROJECT, variant=linux, configurations=cscmake.CONFIGURATIONS, cscmake="csCMake"
    )
    assert build.scope == PerVariant(linux) and build.needs == ("csCMake",)
    assert [c.name for c in build.configurations()] == ["debug", "release", "relWithDebInfo", "paranoid"]


def test_the_default_variants() -> None:
    every = cscmake.default_variants()
    assert len(every) == 20 and len(set(every)) == 20
    linux = cscmake.default_variants(Host.LINUX)
    assert len(linux) == 12 and all(v.platform is not None and v.platform.host is Host.LINUX for v in linux)
    assert (len(cscmake.default_variants(Host.WINDOWS)), len(cscmake.default_variants(Host.MACOS))) == (4, 4)
    assert "csv1-linux-ubuntu24.04-x64-generic-gcc-default-ninjamulticonfig" in {v.name for v in linux}


def test_the_orin_variants_have_their_generic_twins() -> None:
    orin = cscmake.orin_variants()
    assert [v.name for v in orin] == [
        "csv1-linux-ubuntu22.04-arm64-orin-gcc-default-ninja",
        "csv1-linux-ubuntu22.04-arm64-orin-clang-default-ninja",
        "csv1-linux-ubuntu24.04-arm64-orin-gcc-default-ninja",
        "csv1-linux-ubuntu24.04-arm64-orin-clang-default-ninja",
    ]
    families = {v.platform.family for v in cscmake.default_variants(Host.LINUX) if v.platform is not None}
    assert all(v.platform is not None and v.platform.family in families for v in orin)
