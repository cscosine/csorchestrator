from dataclasses import dataclass
from enum import Enum
from typing import assert_never

from csorchestrator.domain.context.context_compiler_generator import (
    Compiler,
    ContextCompilerGenerator,
    GeneratorType,
    GeneratorWithType,
)
from csorchestrator.domain.context.context_os_architecture import (
    ARCHITECTURE_VARIANT_GENERIC,
    OS,
    Architecture,
    ContextOsArchitecture,
    MacOSVersions,
    UbuntuVersions,
    WindowsVersions,
)
from csorchestrator.domain.context.context_os_architecture_compiler_generator import (
    ContextOsArchitectureCompilerGenerator,
    create_context_os_architecture_compiler_generator_string,
    create_context_os_architecture_compiler_generator_string_from_components,
)
from csorchestrator.frontend.github_workflow_translation.github_workflow_matrix_constants import (
    MatrixOsArchCompilerGeneratorGithubConstants,
)

# TODO this is a glue layer between csorchestrator and cscmake
# it should not strictly belong to csorchestrator, but having it in cscmake
# at the moment is complicated: cscmake is normally cloned by project
# therefore it is not available in imports until it is cloned...
# so, for the time being, this can stay here
# once cscmake will be stable and usable via pip install, then we can move this file there


def get_all_supported_os_version_list(os: OS) -> list[str]:
    """Every OS version csorchestrator can generate a workflow for (the csCMake 1.0 presets)."""
    match os:
        case OS.LINUX:
            return [v.value for v in UbuntuVersions]
        case OS.WINDOWS:
            return [WindowsVersions.WIN10.value]
        case OS.MACOS:
            return [v.value for v in MacOSVersions]
        case _:
            assert_never(os)


def get_supported_os_version_list(os: OS) -> list[str]:
    """The OS versions of the default matrix (``get_supported_context_os_architecture_list``).

    Projects that build their own matrix from this list keep the same versions.
    The other supported versions (``get_all_supported_os_version_list``: Ubuntu 26.04, macOS) are opt-in
    per project: ``get_context_list_linux``, ``get_context_list_macos``, passed as ``additional_matrix_list``
    of the recipes.
    """
    match os:
        case OS.LINUX:
            return [UbuntuVersions.UBUNTU_22_04.value, UbuntuVersions.UBUNTU_24_04.value]
        case OS.WINDOWS:
            return [WindowsVersions.WIN10.value]
        case OS.MACOS:
            return []
        case _:
            assert_never(os)


class BuildConfig(Enum):
    DEBUG = "debug"
    RELEASE = "release"
    PARANOID = "paranoid"
    RELWITHDEBINFO = "relWithDebInfo"
    DEBUG_RELEASE = "debug-release"
    DEBUG_RELEASE_RELWITHDEBINFO_PARANOID = "debug-release-relWithDebInfo-paranoid"


def get_supported_build_configs_for_generator_type(
    generator_type: GeneratorType,
) -> list[BuildConfig]:
    match generator_type:
        case GeneratorType.SINGLE_CONFIG:
            return [
                BuildConfig.DEBUG,
                BuildConfig.RELEASE,
                BuildConfig.RELWITHDEBINFO,
                BuildConfig.PARANOID,
            ]
        case GeneratorType.MULTI_CONFIG:
            return [
                BuildConfig.DEBUG,
                BuildConfig.RELEASE,
                BuildConfig.RELWITHDEBINFO,
                BuildConfig.PARANOID,
                BuildConfig.DEBUG_RELEASE,
                BuildConfig.DEBUG_RELEASE_RELWITHDEBINFO_PARANOID,
            ]
        case _:
            assert_never(generator_type)


def get_default_generators_linux(arch: Architecture) -> list[GeneratorWithType]:
    lst: list[GeneratorWithType] = []
    match arch:
        case Architecture.X64:
            lst += [GeneratorWithType.NINJA_MULTI]
        case Architecture.ARM64:
            lst += [GeneratorWithType.NINJA]
        case _:
            assert_never(arch)
    return lst


def get_default_generators_windows() -> list[GeneratorWithType]:
    return [
        GeneratorWithType.MSVC_17_2022,
        GeneratorWithType.MSVC_18_2026,
    ]


def get_supported_compilers_linux() -> list[Compiler]:
    return [Compiler.GCC, Compiler.CLANG]


def get_supported_compilers_windows() -> list[tuple[Compiler, str]]:
    return [
        (Compiler.MSVC, ContextCompilerGenerator.COMPILER_VERSION_DEFAULT),
        (Compiler.MSVC_CLANG, ContextCompilerGenerator.COMPILER_VERSION_DEFAULT),
    ]


def get_supported_compilers_windows_ninja_generator() -> list[tuple[Compiler, str]]:
    return [
        (Compiler.MSVC, ContextCompilerGenerator.COMPILER_VERSION_MSVC_2022_17),
        (Compiler.MSVC_CLANG, ContextCompilerGenerator.COMPILER_VERSION_MSVC_2022_17),
        (Compiler.MSVC, ContextCompilerGenerator.COMPILER_VERSION_MSVC_2026_18),
        (Compiler.MSVC_CLANG, ContextCompilerGenerator.COMPILER_VERSION_MSVC_2026_18),
    ]


def get_supported_generators_macos() -> list[GeneratorWithType]:
    return [GeneratorWithType.NINJA, GeneratorWithType.NINJA_MULTI, GeneratorWithType.XCODE]


def get_default_generators_macos() -> list[GeneratorWithType]:
    return [GeneratorWithType.NINJA_MULTI, GeneratorWithType.XCODE]


def get_supported_compilers_macos() -> list[Compiler]:
    return [Compiler.APPLE_CLANG]


def get_context_list_linux(os_version: str) -> list[ContextOsArchitectureCompilerGenerator]:
    """The Linux variants of one Ubuntu version: x64 Ninja Multi-Config, arm64 Ninja; GCC and Clang."""
    if os_version not in get_all_supported_os_version_list(OS.LINUX):
        raise ValueError(f"unsupported Linux version: {os_version}")

    ret_list: list[ContextOsArchitectureCompilerGenerator] = []
    for arch in [Architecture.X64, Architecture.ARM64]:
        os_arch = ContextOsArchitecture(
            os=OS.LINUX,
            os_version=os_version,
            architecture=arch,
            architecture_variant=ARCHITECTURE_VARIANT_GENERIC,
        )
        for compiler in get_supported_compilers_linux():
            for generator in get_default_generators_linux(arch):
                ccg = ContextCompilerGenerator(
                    compiler_family=compiler,
                    compiler_version=ContextCompilerGenerator.COMPILER_VERSION_DEFAULT,
                    build_generator=generator,
                )
                ret_list.append(
                    ContextOsArchitectureCompilerGenerator(
                        context_os_architecture=os_arch, context_compiler_generator=ccg
                    )
                )
    return ret_list


def get_quality_context_list() -> list[ContextOsArchitectureCompilerGenerator]:
    """Every variant with the quality checks of csCMake (its quality presets, csCMake 1.3.0 and later): Linux Clang,
    every Ubuntu version (x64 Ninja Multi-Config, arm64 Ninja)."""
    return [
        context
        for os_version in get_all_supported_os_version_list(OS.LINUX)
        for context in get_context_list_linux(os_version)
        if context.context_compiler_generator.compiler_family == Compiler.CLANG
    ]


def get_default_quality_context_list() -> list[ContextOsArchitectureCompilerGenerator]:
    """The variant of the quality checks by default: Ubuntu 24.04 x64 Clang Ninja Multi-Config (the checks give the same
    findings in every variant: clang-tidy is pinned, the tests are the same)."""
    return [
        context
        for context in get_quality_context_list()
        if context.context_os_architecture.os_version == UbuntuVersions.UBUNTU_24_04.value
        and context.context_os_architecture.architecture == Architecture.X64
    ]


def is_quality_context(context: ContextOsArchitectureCompilerGenerator) -> bool:
    """The variant has the quality checks of csCMake (``get_quality_context_list``)."""
    return create_context_os_architecture_compiler_generator_string(context) in {
        create_context_os_architecture_compiler_generator_string(c) for c in get_quality_context_list()
    }


def get_context_list_macos(
    os_version: str, generators: list[GeneratorWithType] | None = None
) -> list[ContextOsArchitectureCompilerGenerator]:
    """The macOS variants of one macOS version: arm64 (Apple Silicon), Apple Clang; by default Ninja Multi-Config and
    Xcode (``generators`` to choose among ``get_supported_generators_macos``)."""
    if os_version not in get_all_supported_os_version_list(OS.MACOS):
        raise ValueError(f"unsupported macOS version: {os_version}")
    if generators is None:
        generators = get_default_generators_macos()
    for generator in generators:
        if generator not in get_supported_generators_macos():
            raise ValueError(f"unsupported macOS generator: {generator.generator.value}")

    os_arch = ContextOsArchitecture(
        os=OS.MACOS,
        os_version=os_version,
        architecture=Architecture.ARM64,
        architecture_variant=ARCHITECTURE_VARIANT_GENERIC,
    )
    ret_list: list[ContextOsArchitectureCompilerGenerator] = []
    for compiler in get_supported_compilers_macos():
        for generator in generators:
            ccg = ContextCompilerGenerator(
                compiler_family=compiler,
                compiler_version=ContextCompilerGenerator.COMPILER_VERSION_DEFAULT,
                build_generator=generator,
            )
            ret_list.append(
                ContextOsArchitectureCompilerGenerator(context_os_architecture=os_arch, context_compiler_generator=ccg)
            )
    return ret_list


def get_supported_context_os_architecture_list() -> list[ContextOsArchitectureCompilerGenerator]:
    """The default matrix: Ubuntu 22.04 / 24.04, Windows 10. Ubuntu 26.04 and macOS are opt-in per project."""

    ret_list: list[ContextOsArchitectureCompilerGenerator] = []

    ## LINUX. use multi-config for x64 arch, use single config for arm64 arch
    for os_version in get_supported_os_version_list(OS.LINUX):
        ret_list += get_context_list_linux(os_version)

    ## WINDOWS
    for os_version in get_supported_os_version_list(OS.WINDOWS):
        os_arch = ContextOsArchitecture(
            os=OS.WINDOWS,
            os_version=os_version,
            architecture=Architecture.X64,
            architecture_variant=ARCHITECTURE_VARIANT_GENERIC,
        )

        generators = get_default_generators_windows()
        compilers_and_version = get_supported_compilers_windows()

        for compiler, version in compilers_and_version:
            for generator in generators:
                ccg = ContextCompilerGenerator(
                    compiler_family=compiler,
                    compiler_version=version,
                    build_generator=generator,
                )
                ret_list.append(
                    ContextOsArchitectureCompilerGenerator(
                        context_os_architecture=os_arch, context_compiler_generator=ccg
                    )
                )

    ## MACOS: none by default
    for os_version in get_supported_os_version_list(OS.MACOS):
        ret_list += get_context_list_macos(os_version)

    return ret_list


@dataclass
class ContextOsArchitectureCompilerGeneratorConfig(ContextOsArchitectureCompilerGenerator):
    config: BuildConfig


def get_supported_context_os_architecture_config(
    src: ContextOsArchitectureCompilerGenerator,
) -> list[ContextOsArchitectureCompilerGeneratorConfig]:

    ret_list: list[ContextOsArchitectureCompilerGeneratorConfig] = []

    configs_per_generator_type = get_supported_build_configs_for_generator_type(
        src.context_compiler_generator.build_generator.generator_type
    )
    for config in configs_per_generator_type:
        ret_list.append(
            ContextOsArchitectureCompilerGeneratorConfig(
                context_os_architecture=src.context_os_architecture,
                context_compiler_generator=src.context_compiler_generator,
                config=config,
            )
        )

    return ret_list


def is_config_selected_multi_config_generator(current_config: BuildConfig, requested_config: BuildConfig) -> bool:
    # verbose but defensive, if used without type checks in place
    if (
        requested_config == BuildConfig.DEBUG
        or requested_config == BuildConfig.RELEASE
        or requested_config == BuildConfig.RELWITHDEBINFO
        or requested_config == BuildConfig.PARANOID
        or requested_config == BuildConfig.DEBUG_RELEASE
        or requested_config == BuildConfig.DEBUG_RELEASE_RELWITHDEBINFO_PARANOID
    ):
        return requested_config == current_config
    else:
        return False


def is_config_selected_single_config_generator(current_config: BuildConfig, requested_config: BuildConfig) -> bool:
    if (
        requested_config == BuildConfig.DEBUG
        or requested_config == BuildConfig.RELEASE
        or requested_config == BuildConfig.RELWITHDEBINFO
        or requested_config == BuildConfig.PARANOID
    ) and current_config == requested_config:
        return True
    elif requested_config == BuildConfig.DEBUG_RELEASE:
        if current_config == BuildConfig.DEBUG or current_config == BuildConfig.RELEASE:
            return True
    elif requested_config == BuildConfig.DEBUG_RELEASE_RELWITHDEBINFO_PARANOID and (
        current_config == BuildConfig.DEBUG
        or current_config == BuildConfig.RELEASE
        or current_config == BuildConfig.RELWITHDEBINFO
        or current_config == BuildConfig.PARANOID
    ):
        return True
    return False


def is_config_selected_for_generator(
    generator_type: GeneratorType,
    current_config: BuildConfig,
    requested_config: BuildConfig,
) -> bool:
    match generator_type:
        case GeneratorType.SINGLE_CONFIG:
            return is_config_selected_single_config_generator(
                current_config=current_config, requested_config=requested_config
            )
        case GeneratorType.MULTI_CONFIG:
            return is_config_selected_multi_config_generator(
                current_config=current_config, requested_config=requested_config
            )
        case _:
            assert_never(generator_type)


def workflow_name_from_description(
    description: ContextOsArchitectureCompilerGeneratorConfig,
) -> str:
    supported_build_config_string = create_context_os_architecture_compiler_generator_string(description)

    config_string = description.config.value
    workflow_name = f"workflow-{supported_build_config_string}-{config_string}"
    return workflow_name


def workflow_name_from_matrix_components(config_string: str) -> str:
    return workflow_name_from_components(
        MatrixOsArchCompilerGeneratorGithubConstants.MATRIX_OS_NAME_EMBRACED,
        MatrixOsArchCompilerGeneratorGithubConstants.MATRIX_OS_VERSION_EMBRACED,
        MatrixOsArchCompilerGeneratorGithubConstants.MATRIX_ARCHITECTURE_EMBRACED,
        MatrixOsArchCompilerGeneratorGithubConstants.MATRIX_ARCHITECTURE_VARIANT_EMBRACED,
        MatrixOsArchCompilerGeneratorGithubConstants.MATRIX_COMPILER_EMBRACED,
        MatrixOsArchCompilerGeneratorGithubConstants.MATRIX_COMPILER_VERSION_EMBRACED,
        MatrixOsArchCompilerGeneratorGithubConstants.MATRIX_GENERATOR_EMBRACED,
        config_string,
    )


def workflow_name_from_components(
    os: str,
    os_version: str,
    architecture: str,
    architecture_variant: str,
    compiler: str,
    compiler_version: str,
    build_generator: str,
    config_string: str,
) -> str:

    supported_build_config_string = create_context_os_architecture_compiler_generator_string_from_components(
        os, os_version, architecture, architecture_variant, compiler, compiler_version, build_generator
    )

    workflow_name = f"workflow-{supported_build_config_string}-{config_string}"
    return workflow_name


def get_all_supported_workflow_descriptions(
    selected_config: BuildConfig,
    os_arch_generator: ContextOsArchitectureCompilerGenerator,
) -> list[ContextOsArchitectureCompilerGeneratorConfig]:
    workflow_list: list[ContextOsArchitectureCompilerGeneratorConfig] = []

    for supported_build_config in get_supported_context_os_architecture_config(os_arch_generator):
        if not is_config_selected_for_generator(
            supported_build_config.context_compiler_generator.build_generator.generator_type,
            supported_build_config.config,
            selected_config,
        ):
            continue
        workflow_list.append(supported_build_config)

    return workflow_list
