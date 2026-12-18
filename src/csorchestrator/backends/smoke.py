"""The handlers of ``SmokeStep``: the test's work (``ci.smoke_work``) from the step, done here on a developer's machine,
a ``csorchestrator-ci smoke`` in a generated workflow. There after the variant's part of the release is uploaded: a test
that fails fails the job, so there is no release, and the archives are there to look at."""

import shlex
from dataclasses import replace
from pathlib import Path, PurePosixPath

from csorchestrator.backends.backend import Places
from csorchestrator.backends.github import WORKSPACE, GitHubContext, RunnerNeed
from csorchestrator.backends.local import LocalContext
from csorchestrator.ci.command_line import words
from csorchestrator.ci.smoke_work import SmokeWork, make_smoke, project_files_missing
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.packaging import deployment_folder
from csorchestrator.domain.release import Where
from csorchestrator.domain.result import Result
from csorchestrator.domain.smoke_step import SmokeStep
from csorchestrator.domain.step import Step


def smoke_work(
    step: SmokeStep, workspace: Path | PurePosixPath, project: Path | PurePosixPath, where: Where
) -> SmokeWork:
    assert step.variant is not None  # the project API made it in one
    test, needs = step.test, step.test.needs
    on_runner = where is Where.GITHUB
    return SmokeWork(
        deployment=step.deployment.name,
        command=step.command,
        archives=workspace / deployment_folder(step.variant, step.deployment.name),
        project=project,
        workspace=workspace,
        where=where,
        clean=test.clean,
        exit_code=test.exit_code,
        timeout=test.timeout,
        clean_environment=test.clean_environment,
        environment=(*needs.environment, *(needs.runner_environment if on_runner else ())),
        clean_variables=needs.runner_environment if test.clean and not on_runner else (),
        files=needs.files,
        apt=needs.apt,
        display=needs.display,
        software_opengl=needs.software_opengl,
        assessors=test.assessors,
    )


def check_smoke(step: Step, places: Places) -> tuple[Diagnostic, ...]:
    """The project's files the test names, before anything runs."""
    assert isinstance(step, SmokeStep)
    return tuple(project_files_missing(places.project, step.test.of_the_project))


def run_smoke(step: SmokeStep, context: LocalContext) -> Result[None]:
    project = context.info.project or context.info.workspace  # without one the test names no file of it: checked
    work = smoke_work(step, context.info.workspace, project, Where.LOCAL)
    done = make_smoke(work, context.info.token, context.output)
    return Result(None, tuple(replace(d, step=step.key) for d in done.diagnostics))


def smoke_fragment(step: SmokeStep, context: GitHubContext) -> Result[None]:
    missing = project_files_missing(context.info.project, step.test.of_the_project)
    if missing:
        return Result.failure(replace(d, step=step.key) for d in missing)
    work = smoke_work(step, WORKSPACE, PurePosixPath("."), Where.GITHUB)
    needs = {RunnerNeed.CSORCHESTRATOR} | ({RunnerNeed.PROJECT} if step.test.of_the_project else set())
    which = f" ({step.test.name})" if step.test.name is not None else ""
    machines = ", on the runner and on a clean machine" if step.test.clean else ""
    name = f"Smoke test of deployment {step.deployment.name}{which}{machines}"
    context.add({"name": name, "shell": "bash", "run": shlex.join(words(work))}, needs=frozenset(needs))
    return Result.success(None)
