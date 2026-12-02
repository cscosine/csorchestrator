#!/usr/bin/env python3
import sys
from collections.abc import Sequence
from pathlib import Path

from csorchestrator.application.cli.cli import orchestrator_main_with_default_run
from csorchestrator.application.factory.factory import OptionalOrchestratorWithReport
from csorchestrator.application.recipes.checkout_build import (
    build_repos,
    check_repos_quality,
    checkout_repos,
    create_and_upload_artifacts,
)
from csorchestrator.application.recipes.create_orchestrator import create_default_orchestrator
from csorchestrator.application.recipes.cscmake_release import create_cscmake_release_archive
from csorchestrator.application.recipes.repos_config import (
    RepoRefBuildPublishConfig,
    RepoRefBuildPublishConfigDict,
    extract_build_config_dict,
    extract_repo_list_build_non_none,
    extract_repo_ref_dict,
)
from csorchestrator.domain.orchestrator.workflow_config import Cron, DayOfWeek
from csorchestrator.foundation.core.report import Report
from csorchestrator.frontend.cscmake_presets.supported_variants import (
    BuildConfig,
    get_context_list_linux,
    get_context_list_macos,
)
from csorchestrator.frontend.step.step_get_precompiled_lib_github import identity_mapping_function

from csoptimization_config import (
    LIBRARY_DEPENDENCIES,
    LIBRARY_DEPENDENCIES_DEV,
    install_csoptimization_build_dependencies,
)


def create_orchestrator() -> OptionalOrchestratorWithReport:
    report = Report()

    base_target_dir = Path("_csw")
    base_install_dir = base_target_dir / Path("install")
    base_libs_dir = base_target_dir / Path("libs")
    common_repo_ref = "main"
    cscmake_version = "1.3.0"

    repos: RepoRefBuildPublishConfigDict = {
        "csBlockMatrix": RepoRefBuildPublishConfig(common_repo_ref, BuildConfig.DEBUG_RELEASE_RELWITHDEBINFO_PARANOID),
        "csNelson": RepoRefBuildPublishConfig(common_repo_ref, BuildConfig.DEBUG_RELEASE_RELWITHDEBINFO_PARANOID),
    }

    # convert to dict[str, set(str)]
    library_dependencies: dict[str, set[str]] = {
        name: set(dependencies) for name, dependencies in LIBRARY_DEPENDENCIES.items()
    }

    library_dependencies_dev: dict[str, set[str]] = {
        name: set(dependencies) for name, dependencies in LIBRARY_DEPENDENCIES_DEV.items()
    }

    o = create_default_orchestrator(
        name="csoptimization",
        # staggered weekly run (UTC), one project at a time in the build-train order (no shared runners)
        schedule=Cron.weekly(DayOfWeek.MON, hour=4, minute=10),
        version="0.2.1",
        base_install_dir=base_install_dir,
        additional_files_list=[Path("csoptimization_config.py")],
        repo_dependencies_dict=library_dependencies,
        repo_dependencies_dev_dict=library_dependencies_dev,
        # opt-in variants: Ubuntu 26.04 (as 22.04/24.04), macOS 15/26 (Ninja Multi-Config, Xcode)
        additional_matrix_list=(
            get_context_list_linux("ubuntu26.04")
            + get_context_list_macos("macos15")
            + get_context_list_macos("macos26")
        ),
    )

    # ----------------------------------------------------------------
    checkout_repos(
        orchestrator=o,
        base_target_dir=base_target_dir,
        repo_ref_dict=extract_repo_ref_dict(repos),
        repo_access_token="${{ secrets.ACTIONS_ORG_ACCESS }}",
        release_archive_list=[create_cscmake_release_archive(cscmake_version)],
    )

    # ----------------------------------------------------------------
    # Install Requirements (Linux-Ubuntu) & Get Precompiled Libraries
    #
    # The auto-install helper installs the Linux system requirements for the
    # libraries being built and downloads, transitively and cross-repo, only
    # the managed libraries they need from the third_party_base_libs and
    built_first_party_libs = extract_repo_list_build_non_none(extract_build_config_dict(repos))

    report.append_report(
        install_csoptimization_build_dependencies(
            orchestrator=o,
            base_libs_dir=base_libs_dir,
            required_libs=built_first_party_libs,
            dev=True,
            dependencies_config_path=Path("dependencies"),
            mapping_function=identity_mapping_function,
            download_dependencies_manifest_and_bundle=True,
            phase_name_suffix="csoptimization dependencies",
        )
    )

    # ----------------------------------------------------------------
    build_repos(
        orchestrator=o,
        base_target_dir=base_target_dir,
        repo_build_config_dict=extract_build_config_dict(repos),
    )

    create_and_upload_artifacts(
        orchestrator=o,
        base_install_dir=base_install_dir,
        repos_auto_search_list=built_first_party_libs,
    )

    # ----------------------------------------------------------------
    # last: the quality checks of csCMake (tidy, coverage, sanitize) of the libraries, in Ubuntu 24.04 x64 Clang (the
    # project's .venv first: ./setup.sh)
    check_repos_quality(orchestrator=o, base_target_dir=base_target_dir, repos=built_first_party_libs)

    # single return point
    if report.has_errors():
        return OptionalOrchestratorWithReport.create_report(report)
    return OptionalOrchestratorWithReport.create_result_and_report(o, report)


def main(argv: Sequence[str] | None = None) -> int:
    script_path = str(Path(__file__).resolve())
    return orchestrator_main_with_default_run(script_path, argv)


if __name__ == "__main__":
    sys.exit(main())
