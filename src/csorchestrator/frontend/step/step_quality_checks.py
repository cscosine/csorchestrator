"""The steps of the quality checks of a csCMake build (csCMake 1.3.0 and later): ``tidy``, ``coverage``, ``sanitize``,
in the variants of ``variants`` only (the other variants of the matrix skip it).

The logic is in ``csorchestrator.portable.quality_checks``: the same code runs locally and in the generated GitHub
workflow, where the coverage report is uploaded as an artifact and the summaries go in the job summary.
"""

from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path

from csorchestrator.domain.context.context_os_architecture_compiler_generator import (
    ContextOsArchitectureCompilerGenerator,
    create_context_os_architecture_compiler_generator_string,
)
from csorchestrator.domain.orchestrator.reporter_sink_base import ReporterSinkBase
from csorchestrator.domain.orchestrator.step_base import StepBase
from csorchestrator.foundation.core.report import Report
from csorchestrator.frontend.github_workflow_translation.github_step_interface import GithubStepInterface
from csorchestrator.frontend.github_workflow_translation.github_workflow_matrix_constants import (
    create_context_os_architecture_compiler_generator_string_github_matrix,
)
from csorchestrator.frontend.github_workflow_translation.github_workflow_steps_translations import (
    StepGitHubUploadArtifacts,
    StepRunCommand,
)
from csorchestrator.frontend.github_workflow_translation.matrix_execution_context import (
    JobOrchestratorMatrixExecutionContext,
)
from csorchestrator.frontend.github_workflow_translation.orchestrator_visitor_github_wf_generator import (
    OptionalListGithubStepsWithReport,
    StepCapabilityGithubWorkflow,
)
from csorchestrator.frontend.local_execution.context_local_execution import ContextLocalExecution
from csorchestrator.frontend.local_execution.orchestrator_visitor_local_executor import StepCapabilityLocalExecution
from csorchestrator.frontend.step.templates.utils import (
    fix_path_repr,
    relocate_portable_imports,
    replace_template_variable,
)
from csorchestrator.portable.quality_checks import run_quality_checks


@dataclass
class StepQualityChecksCapabilityGithubWorkflow(StepCapabilityGithubWorkflow):
    step: "StepQualityChecks"

    def to_githubwf(
        self, wf_job: JobOrchestratorMatrixExecutionContext, reporter_sink: ReporterSinkBase
    ) -> OptionalListGithubStepsWithReport:
        return step_quality_checks_to_githubwf(self.step, wf_job)


@dataclass
class StepQualityChecksCapabilityLocalExecution(StepCapabilityLocalExecution):
    step: "StepQualityChecks"

    def execute_locally(self, context: ContextLocalExecution, reporter_sink: ReporterSinkBase) -> Report:
        return execute_step_quality_checks(self.step, context)


# the default id of StepProjectVenv in the job (GitHub step id: one per job)
PROJECT_VENV_STEP_ID = "cs_project_venv"


def quality_checks_if_str(venv_step_id: str) -> str:
    """The ``if:`` of the quality checks: after the ``.venv`` step ``venv_step_id`` succeeded (so in the variants of the
    checks, after a successful build), also after a failed check of another repository."""
    return f"!cancelled() && steps.{venv_step_id}.outcome == 'success'"


@dataclass(kw_only=True)
class StepQualityChecks(StepBase):
    """The quality checks of the build of ``source_dir`` (repository ``repo``), configured and built before (the
    build of its variant, StepCMakeWorkflow), in the variants of ``variants`` only: each check of its
    ``cscmake-checks.json`` (csCMake 1.3.0 and later), the workflow preset ``workflow-<variant>-<check>``. clang-tidy:
    the version of the project (pyproject.toml), from the project's ``.venv`` (StepProjectVenv before), given to
    csCMake (``CSCMAKE_CLANG_TIDY``). The coverage report
    goes in ``reports_dir/<repo>-coverage`` (in GitHub, an artifact), the summaries in the job summary. In GitHub, it
    runs after the step ``venv_step_id`` (StepProjectVenv.step_id) succeeded."""

    repo: str
    source_dir: Path
    variants: list[ContextOsArchitectureCompilerGenerator]
    reports_dir: Path
    venv_step_id: str = PROJECT_VENV_STEP_ID
    _variant_ids: list[str] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        self._variant_ids = [create_context_os_architecture_compiler_generator_string(v) for v in self.variants]
        self.add_capability(StepQualityChecksCapabilityGithubWorkflow(self), StepCapabilityGithubWorkflow)
        self.add_capability(StepQualityChecksCapabilityLocalExecution(self), StepCapabilityLocalExecution)

    @property
    def variant_ids(self) -> list[str]:
        return list(self._variant_ids)


@dataclass
class StepProjectVenvCapabilityGithubWorkflow(StepCapabilityGithubWorkflow):
    step: "StepProjectVenv"

    def to_githubwf(
        self, wf_job: JobOrchestratorMatrixExecutionContext, reporter_sink: ReporterSinkBase
    ) -> OptionalListGithubStepsWithReport:
        steps: list[GithubStepInterface] = [
            StepRunCommand(
                name=self.step.name,
                id=self.step.step_id,
                shell_type="bash",
                run=["./setup.sh"],
                if_str=quality_variants_if_str(self.step.variants),
            )
        ]
        return OptionalListGithubStepsWithReport.create_result_and_report(steps, Report())


@dataclass
class StepProjectVenvCapabilityLocalExecution(StepCapabilityLocalExecution):
    step: "StepProjectVenv"

    def execute_locally(self, context: ContextLocalExecution, reporter_sink: ReporterSinkBase) -> Report:
        return Report().append_info(f"{self.step.name}: the .venv of the project, made by its setup (./setup.sh)")


@dataclass(kw_only=True)
class StepProjectVenv(StepBase):
    """The ``.venv`` of the project, as a developer has it: its setup script (``./setup.sh``: the project with its dev
    dependencies, csorchestrator), in the variants of ``variants`` only. In GitHub, before the quality checks (the jobs
    run without it), its step id ``step_id`` (unique in the job); locally, the developer's own."""

    variants: list[ContextOsArchitectureCompilerGenerator]
    step_id: str = PROJECT_VENV_STEP_ID

    def __post_init__(self) -> None:
        self.add_capability(StepProjectVenvCapabilityGithubWorkflow(self), StepCapabilityGithubWorkflow)
        self.add_capability(StepProjectVenvCapabilityLocalExecution(self), StepCapabilityLocalExecution)


def execute_step_quality_checks(step: StepQualityChecks, context: ContextLocalExecution) -> Report:
    report = Report()
    variant = create_context_os_architecture_compiler_generator_string(
        context.get_active_os_architecture_compiler_generator()
    )
    if variant not in step.variant_ids:
        report.append_info(f"{step.repo}: quality checks not in {variant} (only {', '.join(step.variant_ids)})")
        return report
    base = context.base_folder_path.resolve()
    for error in run_quality_checks(
        source_dir=base / step.source_dir,
        name=step.repo,
        variant=variant,
        project_dir=base,
        reports_dir=base / step.reports_dir,
        summary_file=None,
        log=report.append_info,
    ):
        report.append_error(error)
    return report


def quality_variants_if_str(variants: list[ContextOsArchitectureCompilerGenerator]) -> str:
    """The ``if:`` of the steps: the matrix entry is one of ``variants`` (each field of the matrix compared)."""
    conditions = []
    for v in variants:
        os_arch = v.context_os_architecture
        compiler_generator = v.context_compiler_generator
        fields = {
            "matrix.os": os_arch.os.value.lower(),
            "matrix.os_version": os_arch.os_version.lower(),
            "matrix.architecture": os_arch.architecture.value.lower(),
            "matrix.architecture_variant": os_arch.architecture_variant.lower(),
            "matrix.compiler": compiler_generator.compiler_family.value.lower(),
            "matrix.compiler_version": compiler_generator.compiler_version.lower(),
            "matrix.generator": compiler_generator.build_generator.generator.value.lower(),
        }
        conditions.append("(" + " && ".join(f"{key} == '{value}'" for key, value in fields.items()) + ")")
    return " || ".join(conditions)


def _template(name: str, values: dict[str, str]) -> list[str]:
    """The lines of the template ``templates/<name>``, its variables replaced by ``values`` (Python expressions)."""
    code = files("csorchestrator.frontend.step").joinpath("templates").joinpath(name).read_text(encoding="utf-8")
    code = relocate_portable_imports(code)
    for variable, value in values.items():
        code = replace_template_variable(code, variable, value)
    return code.splitlines()


def step_quality_checks_to_githubwf(
    step: StepQualityChecks, wf_job: JobOrchestratorMatrixExecutionContext
) -> OptionalListGithubStepsWithReport:
    variant = create_context_os_architecture_compiler_generator_string_github_matrix()
    description = wf_job.orchestrator_description
    if_str = quality_checks_if_str(step.venv_step_id)
    lines = _template(
        "run_quality_checks.py",
        {
            "source_dir": fix_path_repr(repr(step.source_dir)),
            "name": repr(step.repo),
            "variant": repr(variant),
            "reports_dir": fix_path_repr(repr(step.reports_dir)),
        },
    )
    # PYTHONPATH: the template imports csorchestratorsdk, copied at the root of the checkout of the project
    steps: list[GithubStepInterface] = [
        StepRunCommand(
            name=step.name,
            shell_type="python",
            run=lines,
            if_str=if_str,
            env={"PYTHONPATH": "${{ github.workspace }}"},
        ),
        # also after a failed check: the report shows what failed
        StepGitHubUploadArtifacts(
            name=f"{step.name}: coverage report",
            if_str=if_str,
            with_name=f"{description.name_and_version_string}-{variant}-{step.repo}-coverage",
            with_path=[(step.reports_dir / f"{step.repo}-coverage").as_posix()],
            if_no_files_found="ignore",
        ),
    ]
    return OptionalListGithubStepsWithReport.create_result_and_report(steps, Report())
