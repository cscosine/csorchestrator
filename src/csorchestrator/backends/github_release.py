"""The GitHub handlers of the steps of a release (``domain.packaging``): csorchestrator's own work, each step's
(``backends.release_steps``) written whole as a ``csorchestrator-ci`` command. The runner needs that command only:
neither the recipe nor the project.

Each variant's job makes its packages and its record, then uploads ``release/<variant>`` as an artifact named as the
variant. The ``release`` job, after every variant's, downloads them in the same folders of its workspace, makes the
release of them (strict: every variant and package there, no local changes) and uploads
``release/<project>-<version>``, the manifest and the archives, as an artifact of that name.
"""

import json
import shlex
from dataclasses import replace
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any

from csorchestrator.backends.github import (
    WORKSPACE,
    GitHubContext,
    JobKind,
    RunnerNeed,
    WorkflowStep,
    matrix_field,
    on_runner,
)
from csorchestrator.backends.release_steps import Places, package_work, record_work, release_work
from csorchestrator.ci.command_line import Work, words
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Package
from csorchestrator.domain.packaging import PackageStep, RecordStep, ReleaseStep, release_folder
from csorchestrator.domain.plan import Selected
from csorchestrator.domain.providing import ProvideStep
from csorchestrator.domain.release import Where
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.workspace import Area

UPLOAD = "actions/upload-artifact@v7"
DOWNLOAD = "actions/download-artifact@v8"
PART_DAYS = "7"
"""How long a variant's part is kept: for the release job, and to run that job again."""
NEEDS = frozenset({RunnerNeed.CSORCHESTRATOR})
THERE = Places(WORKSPACE.joinpath, PurePosixPath("."), Where.GITHUB)
"""A runner: the project's repository in the job's working folder, the workspace in it."""
EXPECTED = "EXPECTED"
HEADERS = "headers"
"""The matrix field of a variant that makes the headers packages: the system they are for."""


class GitHubReleaseCode(StrEnum):
    VARIANTS = "release.github.variants"


def package_fragment(step: PackageStep, context: GitHubContext) -> Result[None]:
    work = package_work(step, context.info.plan, THERE)
    if work.value is None:
        return Result.failure(work.diagnostics)
    if step.kind is Package.HEADERS:  # one step for every system, its name the matrix's
        command = _command(f"Package {step.repo} (headers)", replace(work.value, part=matrix_field(HEADERS)))
        context.add(command, needs=NEEDS, matrix={HEADERS: step.part})
    else:
        context.add(_command(f"Package {step.repo}", work.value), needs=NEEDS)
    return Result.success(None)


def record_fragment(step: RecordStep, context: GitHubContext) -> Result[None]:
    work = record_work(step, context.info.plan, THERE)
    if work.value is None:
        return Result.failure(work.diagnostics)
    part = {"overwrite": True, "retention-days": PART_DAYS}  # a job run again replaces its own
    record = replace(work.value, packages=None)  # those made there: one command for every variant
    upload = _upload(record.variant, str(record.folder), part)
    context.add(_command("Write variant manifest", record), upload, needs=NEEDS)
    return Result.success(None)


def _command(name: str, work: Work) -> WorkflowStep:
    return {"name": name, "shell": "bash", "run": shlex.join(words(work))}


def release_fragment(step: ReleaseStep, context: GitHubContext) -> Result[None]:
    parts = {
        e.step.scope.variant
        for e in context.info.plan.entries
        if isinstance(e.step, RecordStep) and isinstance(e.step.scope, PerVariant) and isinstance(e.decision, Selected)
    }
    missing = [v.name for v in step.variants if v not in parts]
    if missing:
        message = f"a release on GitHub is of every variant; the profile makes no part of {', '.join(missing)}"
        hint = "select the release steps in every variant, or leave the release step out of the profile"
        return Result.failure([Diagnostic.error(GitHubReleaseCode.VARIANTS, message, step=step.key, hint=hint)])
    work = release_work(step, THERE)
    if work.value is None:
        return Result.failure(work.diagnostics)
    *command, expected = words(work.value)  # the expected contents, long, apart: a line per package and variant
    run = {
        "name": f"Assemble release {step.version} (check and merge)",
        "shell": "bash",
        "env": {EXPECTED: _readable(json.loads(expected))},
        "run": f'{shlex.join(command)} "${EXPECTED}"',
    }
    released = _upload(step.folder.name, str(work.value.out), {"overwrite": True})
    context.add(_download(step.variants), run, released, needs=NEEDS, job=JobKind.RELEASE)
    return Result.success(None)


def _readable(data: dict[str, Any]) -> str:
    """JSON, an entry of each table on a line of its own."""
    parts = []
    for key, value in data.items():
        if isinstance(value, dict) and value:
            lines = [f"    {json.dumps(k)}: {json.dumps(v)}" for k, v in value.items()]
            parts.append(f"  {json.dumps(key)}: {{\n" + ",\n".join(lines) + "\n  }")
        else:
            parts.append(f"  {json.dumps(key)}: {json.dumps(value)}")
    return "{\n" + ",\n".join(parts) + "\n}\n"


def _upload(name: str, folder: str, more: dict[str, object]) -> WorkflowStep:
    with_: dict[str, object] = {"name": name, "path": folder, "if-no-files-found": "error", "compression-level": "0"}
    return {"name": f"Upload artifact {name}", "uses": UPLOAD, "with": {**with_, **more}}


def _download(variants: tuple[Variant, ...]) -> WorkflowStep:
    """Every artifact of the run, each in the folder of its name; one alone by its name, in its folder (the action
    puts a single artifact in ``path`` itself)."""
    if len(variants) == 1:
        with_ = {"name": variants[0].name, "path": on_runner(release_folder(variants[0]))}
    else:
        with_ = {"path": on_runner(Area.RELEASE.folder)}
    return {"name": "Download artifacts of all variants", "uses": DOWNLOAD, "with": with_}


def provide_fragment(step: ProvideStep, context: GitHubContext) -> Result[None]:
    """The download of the provider's GitHub release comes with S3g; a workflow never has a developer's folder."""
    return Result.success(None)
