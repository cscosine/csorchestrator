"""The quality checks of a csCMake build: portable logic (the checks of the build, clang-tidy, the runs) and the
generated GitHub steps."""

import json
import os
import sys
from pathlib import Path

import pytest

from csorchestrator.application.recipes.checkout_build import check_repos_quality
from csorchestrator.application.recipes.create_orchestrator import create_default_execution_matrix
from csorchestrator.domain.context.context_os_architecture_compiler_generator import (
    create_context_os_architecture_compiler_generator_string,
)
from csorchestrator.domain.orchestrator.orchestrator import Orchestrator, OrchestratorDescription
from csorchestrator.frontend.cscmake_presets.supported_variants import (
    get_context_list_linux,
    get_default_quality_context_list,
    get_quality_context_list,
)
from csorchestrator.frontend.github_workflow_translation.github_workflow_steps_translations import (
    StepGitHubUploadArtifacts,
    StepRunCommand,
)
from csorchestrator.frontend.github_workflow_translation.matrix_execution_context import (
    JobOrchestratorMatrixExecutionContext,
)
from csorchestrator.frontend.reporters.reporter_sink_dummy import ReporterSinkDummy
from csorchestrator.frontend.step.step_quality_checks import (
    StepProjectVenv,
    StepProjectVenvCapabilityGithubWorkflow,
    StepQualityChecks,
    step_quality_checks_to_githubwf,
)
from csorchestrator.portable.quality_checks import (
    CLANG_TIDY_DEFAULT_VERSION,
    build_dir_of_configure_output,
    clang_tidy_version,
    clang_tidy_version_of,
    find_clang_tidy,
    read_checks,
    run_quality_checks,
)

VARIANT = "csv1-linux-ubuntu24.04-x64-generic-clang-default-ninjamulticonfig"


def _checks(build_dir: Path, checks: dict[str, str]) -> None:
    build_dir.mkdir(parents=True, exist_ok=True)
    data = {"version": 1, "checks": {name: {"configuration": config} for name, config in checks.items()}}
    (build_dir / "cscmake-checks.json").write_text(json.dumps(data), encoding="utf-8")


def test_the_default_variant_is_ubuntu_2404_x64_clang() -> None:
    assert [
        create_context_os_architecture_compiler_generator_string(c) for c in get_default_quality_context_list()
    ] == [VARIANT]


def test_the_quality_variants_are_the_linux_clang_ones() -> None:
    ids = [create_context_os_architecture_compiler_generator_string(c) for c in get_quality_context_list()]
    assert VARIANT in ids
    assert "csv1-linux-ubuntu22.04-arm64-generic-clang-default-ninja" in ids
    assert all("-clang-" in i for i in ids) and all(i.startswith("csv1-linux-") for i in ids)


def test_a_variant_without_the_checks_is_refused() -> None:
    gcc = [
        c for c in get_context_list_linux("ubuntu24.04") if c.context_compiler_generator.compiler_family.value == "gcc"
    ]
    with pytest.raises(ValueError, match="no quality checks in this variant"):
        check_repos_quality(
            Orchestrator("app", "1.0.0", create_default_execution_matrix([])), Path("_csw"), ["lib"], variants=gcc[:1]
        )


def test_the_project_itself_is_checked_with_check_self() -> None:
    """check_self: the project's own build (./, named as the orchestrator) first, then the repositories."""
    orchestrator = Orchestrator("app", "1.0.0", create_default_execution_matrix([]))

    check_repos_quality(orchestrator, Path("_csw"), ["lib"], check_self=True)

    checks = [s for s in orchestrator.phases[-1].steps if isinstance(s, StepQualityChecks)]
    assert [(s.repo, s.source_dir) for s in checks] == [("app", Path("./")), ("lib", Path("_csw/lib"))]


def test_nothing_to_check_is_refused() -> None:
    with pytest.raises(ValueError, match="nothing to check"):
        check_repos_quality(Orchestrator("app", "1.0.0", create_default_execution_matrix([])), Path("_csw"))


@pytest.mark.skipif(sys.platform == "win32", reason="the fake clang-tidy is a script with a shebang")
def test_clang_tidy_version_of(tmp_path: Path) -> None:
    clang_tidy = tmp_path / "clang-tidy"
    clang_tidy.write_text("#!/bin/sh\necho 'Ubuntu LLVM version 18.1.3'\n", encoding="utf-8")
    clang_tidy.chmod(0o755)
    assert clang_tidy_version_of(str(clang_tidy)) == "18.1.3"
    assert clang_tidy_version_of(str(tmp_path / "missing")) is None


def test_build_dir_of_configure_output() -> None:
    output = "-- Configuring done\n-- Generating done\n-- Build files have been written to: /w/_csw/build/v1/lib\n"
    assert build_dir_of_configure_output(output) == Path("/w/_csw/build/v1/lib")
    assert build_dir_of_configure_output("-- Configuring incomplete") is None


def test_read_checks(tmp_path: Path) -> None:
    assert read_checks(tmp_path) is None
    _checks(tmp_path, {"tidy": "Paranoid", "coverage": "Coverage"})
    assert read_checks(tmp_path) == {"tidy": "Paranoid", "coverage": "Coverage"}


def test_clang_tidy_version_of_the_project(tmp_path: Path) -> None:
    assert clang_tidy_version(tmp_path) == CLANG_TIDY_DEFAULT_VERSION
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "p"\n[project.optional-dependencies]\ndev = ["pytest>=9", "clang-tidy==19.1.0"]\n',
        encoding="utf-8",
    )
    assert clang_tidy_version(tmp_path) == "19.1.0"


def _fake_tools(folder: Path, build_dir: Path, failing: str) -> None:
    """A cmake that reports build_dir on --preset and fails the workflow preset of the check failing; a clang-tidy."""
    folder.mkdir()
    cmake = folder / "cmake"
    cmake.write_text(
        f"""#!{sys.executable}
import sys
args = sys.argv[1:]
if args[:1] == ["--preset"]:
    with open({str(folder / "configure.txt")!r}, "a") as configure:
        configure.write(" ".join(args) + "\\n")
    print("-- Build files have been written to: {build_dir.as_posix()}")
    sys.exit(0)
with open({str(folder / "calls.txt")!r}, "a") as calls:
    calls.write(" ".join(args) + "\\n")
sys.exit(1 if args[-1].endswith("-{failing}") else 0)
""",
        encoding="utf-8",
    )
    cmake.chmod(0o755)
    clang_tidy = folder / "clang-tidy"
    clang_tidy.write_text(f"#!/bin/sh\necho 'LLVM version {CLANG_TIDY_DEFAULT_VERSION}'\n", encoding="utf-8")
    clang_tidy.chmod(0o755)


@pytest.mark.skipif(sys.platform == "win32", reason="the fake tools are scripts with a shebang")
def test_run_quality_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every check of the build runs, also after a failed one; the summary lists each (not enabled too), with the
    errors of tidy; the coverage report is copied."""
    build_dir = tmp_path / "build" / "lib"
    _checks(build_dir, {"tidy": "Paranoid", "coverage": "Coverage"})
    (build_dir / "tidy").mkdir()
    (build_dir / "tidy" / "summary.md").write_text("clang-tidy (Paranoid): 2 errors, 1 warnings\n", encoding="utf-8")
    (build_dir / "tidy" / "findings.txt").write_text(
        f"{tmp_path.as_posix()}/lib/A.hpp:3:1: error: use nullptr [modernize-use-nullptr] (lib: strict)\n"
        f"{tmp_path.as_posix()}/lib/B.cpp:5:2: warning: use auto [modernize-use-auto] (libTests: basic)\n"
        f"{tmp_path.as_posix()}/lib/B.cpp:9:4: error: use after move [bugprone-use-after-move] (libTests: basic)\n",
        encoding="utf-8",
    )
    (build_dir / "coverage" / "html").mkdir(parents=True)
    (build_dir / "coverage" / "html" / "index.html").write_text("<html/>", encoding="utf-8")
    (build_dir / "coverage" / "summary.md").write_text("lines 99.00 %\n", encoding="utf-8")
    tools = tmp_path / "tools"
    _fake_tools(tools, build_dir, failing="tidy")
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ.get("PATH", ""))
    summary = tmp_path / "summary.md"

    errors = run_quality_checks(
        source_dir=tmp_path,
        name="lib",
        variant=VARIANT,
        project_dir=tmp_path,
        reports_dir=tmp_path / "reports",
        summary_file=summary,
        log=lambda _: None,
    )

    assert errors == [f"lib: tidy failed (cmake --workflow --preset workflow-{VARIANT}-tidy)"]
    calls = (tools / "calls.txt").read_text(encoding="utf-8").splitlines()
    assert calls == [f"--workflow --preset workflow-{VARIANT}-tidy", f"--workflow --preset workflow-{VARIANT}-coverage"]
    text = summary.read_text(encoding="utf-8")
    assert f"### lib ({VARIANT})" in text
    # the errors of tidy, their files relative to the source folder; not the warnings
    assert (
        "❌ **tidy**: failed\n\nclang-tidy (Paranoid): 2 errors, 1 warnings\n\n```text\n"
        "lib/A.hpp:3:1: error: use nullptr [modernize-use-nullptr] (lib: strict)\n"
        "lib/B.cpp:9:4: error: use after move [bugprone-use-after-move] (libTests: basic)\n```\n"
    ) in text
    assert "✅ **coverage**: passed\n\nlines 99.00 %\n" in text
    assert "➖ **sanitize**: not enabled" in text
    assert (tmp_path / "reports" / "lib-coverage" / "index.html").is_file()
    configure = (tools / "configure.txt").read_text(encoding="utf-8")
    assert f"--preset {VARIANT} -DCSCMAKE_CLANG_TIDY={(tools / 'clang-tidy').as_posix()}" in configure


@pytest.mark.skipif(sys.platform == "win32", reason="the fake tools are scripts with a shebang")
def test_a_build_without_the_checks_file_has_no_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    build_dir = tmp_path / "build" / "lib"
    build_dir.mkdir(parents=True)
    tools = tmp_path / "tools"
    _fake_tools(tools, build_dir, failing="tidy")
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ.get("PATH", ""))
    summary = tmp_path / "summary.md"

    errors = run_quality_checks(tmp_path, "lib", VARIANT, tmp_path, tmp_path / "r", summary, lambda _: None)

    assert errors == []
    assert not (tools / "calls.txt").exists()
    assert "no quality checks" in summary.read_text(encoding="utf-8")


def _job() -> JobOrchestratorMatrixExecutionContext:
    description = OrchestratorDescription("app", "1.0.0", "app-1.0.0")
    return JobOrchestratorMatrixExecutionContext(orchestrator_description=description, matrix_includes=[])


def test_github_steps_of_the_quality_checks() -> None:
    """A Python step running the portable code (valid Python), then the upload of the coverage report: both after the
    .venv of the project (in the quality variants only), also after a failed check."""
    step = StepQualityChecks(
        name="lib quality checks",
        description="",
        repo="lib",
        source_dir=Path("_csw/lib"),
        variants=get_default_quality_context_list(),
        reports_dir=Path("_csw/quality-reports"),
    )

    steps = step_quality_checks_to_githubwf(step, _job()).result_or([])

    assert len(steps) == 2
    run, upload = steps
    assert isinstance(run, StepRunCommand) and isinstance(upload, StepGitHubUploadArtifacts)
    code = "\n".join(run.run)
    compile(code, "run_quality_checks.py", "exec")
    assert "from csorchestratorsdk.portable.quality_checks import run_quality_checks" in code
    assert "name = 'lib'" in code
    assert run.if_str == "!cancelled() && steps.cs_project_venv.outcome == 'success'"
    assert upload.if_str == run.if_str
    assert upload.with_path == ["_csw/quality-reports/lib-coverage"]
    assert upload.with_name.startswith("app-1.0.0-") and upload.with_name.endswith("-lib-coverage")
    assert upload.to_dict()["with"]["if-no-files-found"] == "ignore"


def test_the_quality_checks_follow_the_venv_step_of_their_id() -> None:
    """Another id of the .venv step: the step and the checks given it use it."""
    venv = StepProjectVenv(name="venv", description="", variants=get_default_quality_context_list(), step_id="my_venv")
    step = StepQualityChecks(
        name="lib quality checks",
        description="",
        repo="lib",
        source_dir=Path("_csw/lib"),
        variants=get_default_quality_context_list(),
        reports_dir=Path("_csw/quality-reports"),
        venv_step_id=venv.step_id,
    )

    venv_steps = StepProjectVenvCapabilityGithubWorkflow(venv).to_githubwf(_job(), ReporterSinkDummy()).result_or([])
    run, upload = step_quality_checks_to_githubwf(step, _job()).result_or([])

    assert isinstance(venv_steps[0], StepRunCommand) and venv_steps[0].id == "my_venv"
    assert isinstance(run, StepRunCommand) and isinstance(upload, StepGitHubUploadArtifacts)
    assert run.if_str == upload.if_str == "!cancelled() && steps.my_venv.outcome == 'success'"


def test_github_step_of_the_project_venv() -> None:
    """The setup of the project (its .venv), in the quality variants only, before the checks."""
    step = StepProjectVenv(name="project .venv", description="", variants=get_default_quality_context_list())

    steps = StepProjectVenvCapabilityGithubWorkflow(step).to_githubwf(_job(), ReporterSinkDummy()).result_or([])

    assert len(steps) == 1 and isinstance(steps[0], StepRunCommand)
    assert steps[0].run == ["./setup.sh"]
    assert steps[0].id == "cs_project_venv"
    assert steps[0].if_str == (
        "(matrix.os == 'linux' && matrix.os_version == 'ubuntu24.04' && matrix.architecture == 'x64' && "
        "matrix.architecture_variant == 'generic' && matrix.compiler == 'clang' && matrix.compiler_version == 'default'"
        " && matrix.generator == 'ninjamulticonfig')"
    )


@pytest.mark.skipif(sys.platform == "win32", reason="the fake clang-tidy is a script with a shebang")
def test_the_clang_tidy_of_the_project_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The .venv of the project first; another version (e.g. of the runner, on PATH) is not taken."""
    monkeypatch.setenv("PATH", "")
    assert find_clang_tidy(tmp_path)[0] is None
    scripts = tmp_path / ".venv" / "bin"
    scripts.mkdir(parents=True)
    clang_tidy = scripts / "clang-tidy"
    clang_tidy.write_text("#!/bin/sh\necho 'LLVM version 18.1.3'\n", encoding="utf-8")
    clang_tidy.chmod(0o755)
    path, error = find_clang_tidy(tmp_path)
    assert path is None and error is not None and f"no clang-tidy {CLANG_TIDY_DEFAULT_VERSION}" in error
    clang_tidy.write_text(f"#!/bin/sh\necho 'LLVM version {CLANG_TIDY_DEFAULT_VERSION}'\n", encoding="utf-8")
    assert find_clang_tidy(tmp_path) == (clang_tidy, None)
