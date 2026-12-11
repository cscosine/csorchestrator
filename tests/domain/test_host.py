from dataclasses import replace

import pytest

from csorchestrator.domain.host import HostPlatform, OffByDefault, Unrunnable, runnable_here, unrunnable
from csorchestrator.domain.platform import (
    Architecture,
    ArchitectureVariant,
    Compiler,
    CompilerVersion,
    Difference,
    Generator,
    Host,
    Match,
    OsVersion,
    Platform,
    avoid_order,
    compatible,
    match,
    most_compatible,
)
from csorchestrator.domain.scope import Variant
from csorchestrator.toolbox import cscmake

U22, ARM, NINJA, GCC, CLANG = OsVersion.UBUNTU_22_04, Architecture.ARM64, Generator.NINJA, Compiler.GCC, Compiler.CLANG
ORIN, GENERIC = ArchitectureVariant.ORIN, ArchitectureVariant.GENERIC


def _arm(compiler: Compiler, machine: ArchitectureVariant = GENERIC) -> Variant:
    return cscmake.variant(Host.LINUX, U22, ARM, compiler, NINJA, architecture_variant=machine)


def _platform(v: Variant) -> Platform:
    assert v.platform is not None
    return v.platform


GENERIC_GCC, GENERIC_CLANG, ORIN_GCC, ORIN_CLANG = _arm(GCC), _arm(CLANG), _arm(GCC, ORIN), _arm(CLANG, ORIN)
JETSON = HostPlatform(
    host=Host.LINUX,
    os_version=U22,
    architecture=ARM,
    architecture_variant=ORIN,
    compilers=frozenset({GCC, CLANG}),
    generators=frozenset({NINJA, Generator.NINJA_MULTI_CONFIG}),
)
RASPBERRY = HostPlatform(
    host=Host.LINUX, os_version=U22, architecture=ARM, compilers=frozenset({GCC, CLANG}), generators=frozenset({NINJA})
)


def _running(variants: tuple[Variant, ...], host: HostPlatform) -> set[Variant]:
    return {v for v, reason in runnable_here(variants, host).items() if reason is None}


def test_on_an_orin_its_variants_run_their_generic_ones_when_chosen() -> None:
    verdicts = runnable_here((GENERIC_GCC, GENERIC_CLANG, ORIN_GCC, ORIN_CLANG), JETSON)
    assert verdicts == {
        GENERIC_GCC: OffByDefault.MORE_SPECIFIC,
        GENERIC_CLANG: OffByDefault.MORE_SPECIFIC,
        ORIN_GCC: None,
        ORIN_CLANG: None,
    }


def test_without_an_orin_variant_the_generic_ones_run_on_an_orin() -> None:
    assert _running((GENERIC_GCC, GENERIC_CLANG), JETSON) == {GENERIC_GCC, GENERIC_CLANG}


def test_the_rule_is_per_family() -> None:
    assert _running((GENERIC_GCC, ORIN_CLANG), JETSON) == {GENERIC_GCC, ORIN_CLANG}
    assert runnable_here((GENERIC_CLANG, ORIN_CLANG), JETSON)[GENERIC_CLANG] is OffByDefault.MORE_SPECIFIC


def test_an_orin_variant_does_not_run_on_another_arm64_machine() -> None:
    verdicts = runnable_here((GENERIC_GCC, ORIN_GCC), RASPBERRY)
    assert verdicts == {GENERIC_GCC: None, ORIN_GCC: Unrunnable.ARCHITECTURE_VARIANT}


def test_an_orin_variant_not_runnable_here_leaves_its_generic_one() -> None:
    gcc_only = HostPlatform(
        host=Host.LINUX,
        os_version=U22,
        architecture=ARM,
        architecture_variant=ORIN,
        compilers=frozenset({GCC}),
        generators=frozenset({NINJA}),
    )
    verdicts = runnable_here((GENERIC_CLANG, ORIN_CLANG, ORIN_GCC), gcc_only)
    assert verdicts == {GENERIC_CLANG: Unrunnable.COMPILER, ORIN_CLANG: Unrunnable.COMPILER, ORIN_GCC: None}


X64_GCC = HostPlatform(
    host=Host.LINUX,
    os_version=OsVersion.UBUNTU_24_04,
    architecture=Architecture.X64,
    compilers=frozenset({GCC}),
    generators=frozenset({NINJA, Generator.NINJA_MULTI_CONFIG}),
)
MAC_NO_XCODE = HostPlatform(
    host=Host.MACOS,
    os_version=OsVersion.MACOS_15,
    architecture=ARM,
    compilers=frozenset({Compiler.APPLE_CLANG}),
    generators=frozenset({NINJA, Generator.NINJA_MULTI_CONFIG}),
)


@pytest.mark.parametrize(
    ("variant", "host", "reason"),
    [
        (
            cscmake.variant(
                Host.WINDOWS, OsVersion.WINDOWS_10, Architecture.X64, Compiler.MSVC, Generator.VISUAL_STUDIO_2022
            ),
            X64_GCC,
            Unrunnable.HOST,
        ),
        (cscmake.variant(Host.LINUX, U22, Architecture.X64, GCC, NINJA), X64_GCC, Unrunnable.OS_VERSION),
        (cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, ARM, GCC, NINJA), X64_GCC, Unrunnable.ARCHITECTURE),
        (
            cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, CLANG, NINJA),
            X64_GCC,
            Unrunnable.COMPILER,
        ),
        (cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, GCC, NINJA), X64_GCC, None),
        (
            cscmake.variant(Host.MACOS, OsVersion.MACOS_15, ARM, Compiler.APPLE_CLANG, Generator.XCODE),
            MAC_NO_XCODE,
            Unrunnable.GENERATOR,
        ),
        (
            cscmake.variant(Host.MACOS, OsVersion.MACOS_15, ARM, Compiler.APPLE_CLANG, Generator.NINJA_MULTI_CONFIG),
            MAC_NO_XCODE,
            None,
        ),
    ],
)
def test_why_a_variant_does_not_run(variant: Variant, host: HostPlatform, reason: Unrunnable | None) -> None:
    assert unrunnable(_platform(variant), host) is reason


def test_a_compiler_version_not_installed() -> None:
    windows = HostPlatform(
        host=Host.WINDOWS,
        os_version=OsVersion.WINDOWS_10,
        architecture=Architecture.X64,
        compilers=frozenset({Compiler.MSVC}),
        compiler_versions=frozenset({CompilerVersion.DEFAULT, CompilerVersion.MSVC_2022}),
        generators=frozenset({NINJA, Generator.VISUAL_STUDIO_2022}),
    )
    ninja_2026 = cscmake.variant(
        Host.WINDOWS,
        OsVersion.WINDOWS_10,
        Architecture.X64,
        Compiler.MSVC,
        NINJA,
        compiler_version=CompilerVersion.MSVC_2026,
    )
    assert unrunnable(_platform(ninja_2026), windows) is Unrunnable.COMPILER_VERSION


def test_an_os_cscmake_does_not_know() -> None:
    unknown = HostPlatform(host=Host.LINUX, os_version=None, architecture=ARM, compilers=frozenset({GCC}))
    assert unrunnable(_platform(GENERIC_GCC), unknown) is Unrunnable.OS_VERSION


def test_a_variant_that_is_only_a_name_runs_everywhere() -> None:
    assert runnable_here((Variant("fake"),), RASPBERRY) == {Variant("fake"): None}


def test_the_match_of_a_family() -> None:
    target = _platform(ORIN_GCC)
    assert match(_platform(ORIN_GCC), target) is Match.EXACT
    assert match(_platform(GENERIC_GCC), target) is Match.FALLBACK
    assert match(_platform(GENERIC_CLANG), target) is None  # another family
    assert match(_platform(ORIN_GCC), _platform(GENERIC_GCC)) is None  # made for another machine


def test_a_consumer_takes_the_providers_most_compatible_package() -> None:
    packages = [(v.name, _platform(v)) for v in (GENERIC_GCC, ORIN_GCC, GENERIC_CLANG)]
    assert most_compatible(packages, _platform(ORIN_GCC)) == (ORIN_GCC.name, ())
    # the machine's own build first, even from the other compiler of the same runtime
    assert most_compatible(packages, _platform(ORIN_CLANG)) == (ORIN_GCC.name, (Difference.COMPILER,))
    assert most_compatible(packages[::2], _platform(ORIN_CLANG)) == (GENERIC_CLANG.name, (Difference.GENERIC,))
    only_gcc = [(GENERIC_GCC.name, _platform(GENERIC_GCC))]
    assert most_compatible(only_gcc, _platform(GENERIC_CLANG)) == (GENERIC_GCC.name, (Difference.COMPILER,))
    assert most_compatible([(ORIN_GCC.name, _platform(ORIN_GCC))], _platform(GENERIC_GCC)) is None
    # the recipe's order: the same compiler before the machine's own code
    same_compiler = most_compatible(packages, _platform(ORIN_CLANG), avoid=(Difference.COMPILER,))
    assert same_compiler == (GENERIC_CLANG.name, (Difference.GENERIC,))
    assert avoid_order((Difference.COMPILER,)) == (
        Difference.COMPILER,
        Difference.GENERIC,
        Difference.COMPILER_VERSION,
        Difference.GENERATOR,
    )


def _windows(compiler: Compiler, generator: Generator, version: CompilerVersion = CompilerVersion.DEFAULT) -> Platform:
    return Platform(
        host=Host.WINDOWS,
        os_version=OsVersion.WINDOWS_10,
        architecture=Architecture.X64,
        compiler=compiler,
        generator=generator,
        compiler_version=version,
    )


def test_what_fits_a_consumer_of_another_variant() -> None:
    """csqt6's case: Qt built in a few variants, every consumer of the OS takes one of them."""
    msvc_2022 = _windows(Compiler.MSVC, Generator.NINJA, CompilerVersion.MSVC_2022)
    clang_cl_2026 = _windows(Compiler.MSVC_CLANG, Generator.VISUAL_STUDIO_2026)
    assert compatible(msvc_2022, clang_cl_2026) == (
        Difference.COMPILER,
        Difference.COMPILER_VERSION,
        Difference.GENERATOR,
    )
    assert compatible(clang_cl_2026, msvc_2022) is None  # a newer MSVC than the consumer's
    assert compatible(_platform(GENERIC_GCC), _platform(GENERIC_CLANG)) == (Difference.COMPILER,)  # libstdc++
    mac = Platform(
        host=Host.MACOS,
        os_version=OsVersion.MACOS_15,
        architecture=Architecture.ARM64,
        compiler=Compiler.APPLE_CLANG,
        generator=Generator.NINJA,
    )
    assert compatible(mac, replace(mac, generator=Generator.XCODE)) == (Difference.GENERATOR,)
    assert compatible(mac, replace(mac, os_version=OsVersion.MACOS_26)) is None
    linux = _platform(GENERIC_GCC)
    assert compatible(replace(mac, host=linux.host, os_version=linux.os_version), linux) is None  # libc++
    assert compatible(_platform(GENERIC_GCC), replace(linux, architecture=Architecture.X64)) is None
