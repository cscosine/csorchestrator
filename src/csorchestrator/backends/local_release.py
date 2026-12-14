"""The local handlers of the steps of a release (``domain.packaging``): each one's work (``backends.release_steps``)
done by ``ci.release_work``, the code a GitHub runner runs too. A release made here is of the variants built here."""

from dataclasses import replace
from typing import TypeVar

from csorchestrator.backends.local import LocalContext
from csorchestrator.backends.release_steps import Places, deployment_work, package_work, record_work, release_work
from csorchestrator.ci.command_line import do
from csorchestrator.ci.deployment_work import DeploymentWork
from csorchestrator.ci.release_work import PackageWork, RecordWork, ReleaseWork
from csorchestrator.domain.packaging import DeploymentStep, PackageStep, RecordStep, ReleaseStep
from csorchestrator.domain.release import Where
from csorchestrator.domain.result import Result

W = TypeVar("W", PackageWork, DeploymentWork, RecordWork, ReleaseWork)


def _here(context: LocalContext) -> Places:
    return Places(context.info.workspace.joinpath, context.info.project, Where.LOCAL)


def run_package(step: PackageStep, context: LocalContext) -> Result[None]:
    return _run(package_work(step, context.info.plan, _here(context)), context)


def run_deployment(step: DeploymentStep, context: LocalContext) -> Result[None]:
    return _run(deployment_work(step, context.info.plan, _here(context)), context)


def run_record(step: RecordStep, context: LocalContext) -> Result[None]:
    return _run(record_work(step, context.info.plan, _here(context)), context)


def run_release(step: ReleaseStep, context: LocalContext) -> Result[None]:
    return _run(release_work(step, _here(context)), context)


def _run(work: Result[W], context: LocalContext) -> Result[None]:
    if work.value is None:
        return Result.failure(work.diagnostics)
    done = do(work.value, context.info.token, context.output)
    diagnostics = tuple(replace(d, step=context.step.key) for d in done.diagnostics)
    if done.value is None:
        return Result.failure(diagnostics)
    for line in done.value:
        context.output(line)
    return Result.success(None, diagnostics)
