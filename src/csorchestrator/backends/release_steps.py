"""The work of the steps of a release (``domain.packaging``) said by plain values (``ci.release_work``), from each step
and the plan it is in: what the local handlers do (``backends.local_release``) and what a generated workflow writes
(``backends.github_release``). ``Places``: where the workspace's folders and the project's are, there."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import PurePath, PurePosixPath

from csorchestrator.ci.deployment_work import DeploymentCode, DeploymentWork
from csorchestrator.ci.release_work import PackageWork, RecordWork, ReleaseWork, ReleaseWorkCode, SourceFolder
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.packaging import DeploymentStep, PackageStep, RecordStep, ReleaseStep, release_folder
from csorchestrator.domain.plan import Plan, resolve_need
from csorchestrator.domain.release import Where, expected_release
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import PerVariant
from csorchestrator.domain.step import Step
from csorchestrator.domain.workspace import Area


@dataclass(frozen=True)
class Places:
    """``workspace``: a folder of the workspace, where it is; ``project``: the project's (``None``: not known);
    ``where``: the machine."""

    workspace: Callable[[PurePosixPath], PurePath]
    project: PurePath | None
    where: Where


def _steps(plan: Plan) -> dict[StepKey, Step]:
    return {e.step.key: e.step for e in plan.entries}


def package_work(step: PackageStep, plan: Plan, places: Places) -> Result[PackageWork]:
    steps = _steps(plan)
    found = resolve_need(step.build, step.scope, steps)
    installed = steps[found].installed() if found is not None else None
    if installed is None or step.folder is None:  # validate_against says why
        message = f"no install of {step.build!r} to package"
        return Result.failure([Diagnostic.error(ReleaseWorkCode.NOT_INSTALLED, message, step=step.key)])
    return Result.success(
        PackageWork(
            project=step.project,
            version=step.version,
            repo=step.repo,
            part=step.part,
            configurations=installed.configurations,
            install=places.workspace(installed.folder),
            out=places.workspace(step.folder),
            package_version=step.package_version,
        )
    )


def deployment_work(step: DeploymentStep, plan: Plan, places: Places) -> Result[DeploymentWork]:
    assert isinstance(step.scope, PerVariant)  # validate says so before any run
    steps = _steps(plan)
    found = resolve_need(step.build, step.scope, steps)
    deploys = steps[found].deploys() if found is not None else None
    if deploys is None or step.folder is None:  # validate_against says why
        message = f"no build {step.build!r} to take the deployment {step.deployment.name} from"
        return Result.failure([Diagnostic.error(DeploymentCode.NOT_BUILT, message, step=step.key)])
    return Result.success(
        DeploymentWork(
            project=step.project,
            version=step.version,
            deployment=step.deployment,
            part=step.scope.variant.name,
            configurations=deploys.configurations,
            build=places.workspace(deploys.folder),
            out=places.workspace(step.folder),
        )
    )


def record_work(step: RecordStep, plan: Plan, places: Places) -> Result[RecordWork]:
    assert isinstance(step.scope, PerVariant)  # validate says so before any run
    steps = _steps(plan)
    sources: list[SourceFolder] = []
    for source in step.sources:
        if source.checkout is None:
            folder, ref, missing = places.project, None, "no project folder"
        else:
            checkout = _checkout(source.checkout, step, steps)
            missing = f"no checkout {source.checkout!r}"
            folder = None if checkout is None else checkout.local_path or places.workspace(checkout.folder)
            ref = checkout.ref if checkout is not None else None
        if folder is None:
            message = f"{source.repo}: {missing}"
            return Result.failure([Diagnostic.error(ReleaseWorkCode.SOURCE, message, step=step.key)])
        sources.append(SourceFolder(source.repo, folder, ref))
    cscmake = _checkout(step.cscmake, step, steps) if step.cscmake is not None else None
    return Result.success(
        RecordWork(
            project=step.project,
            version=step.version,
            variant=step.scope.variant.name,
            packages=step.packages,
            sources=tuple(sources),
            folder=places.workspace(release_folder(step.scope.variant)),
            where=places.where,
            cscmake=cscmake.ref if cscmake is not None else None,
            deployments=step.deployments,
            deploy=places.workspace(Area.DEPLOY.folder / step.scope.variant.name) if cscmake is not None else None,
        )
    )


def release_work(step: ReleaseStep, places: Places) -> Result[ReleaseWork]:
    expected = expected_release(
        step.project, step.version, step.published, step.variants, dict(step.providers), step.deployments
    )
    if expected.value is None:
        return Result.failure(replace(d, step=step.key) for d in expected.errors)
    parts, out = places.workspace(Area.RELEASE.folder), places.workspace(step.folder)
    return Result.success(ReleaseWork(expected=expected.value, parts=parts, out=out, where=places.where))


def _checkout(step_id: str, step: Step, steps: Mapping[StepKey, Step]) -> Checkout | None:
    found = resolve_need(step_id, step.scope, steps)
    checkout = steps[found] if found is not None else None
    return checkout if isinstance(checkout, Checkout) else None
