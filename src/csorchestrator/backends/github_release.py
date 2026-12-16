"""The GitHub handlers of the steps of a release (``domain.packaging``): csorchestrator's own work, each step's
(``backends.release_steps``) written whole as a ``csorchestrator-ci`` command. The runner needs that command only:
neither the recipe nor the project.

Each variant's job makes its packages and its record, then uploads ``release/<variant>`` as an artifact named as the
variant. The ``release`` job, after every variant's, downloads them in the same folders of its workspace, makes the
release of them (strict: every variant and package there, no local changes) and uploads
``release/<project>-<version>``, the manifest and the archives, as an artifact of that name.

A release is published by a tag. ``v<version>-rc<n>``, a candidate: the ``publish`` job, after the release's, makes
the GitHub pre-release of that tag with those files, under the candidate's version (``csorchestrator-ci stamp``).
``v<version>``, the final: nothing is built, the ``promote`` job makes its GitHub release from the files of the last
candidate published on the same commit (``csorchestrator-ci promote``). Both with ``gh``, of the runner's image; a
release already there is never changed (the job fails).
"""

import json
import os
import shlex
from dataclasses import replace
from enum import StrEnum
from pathlib import PurePath, PurePosixPath
from typing import Any

from csorchestrator.backends.github import (
    THE_TAGS_VERSION,
    WORKSPACE,
    GitHubContext,
    JobKind,
    RunnerNeed,
    WorkflowStep,
    matrix_field,
    on_runner,
)
from csorchestrator.backends.release_steps import Places, deployment_work, package_work, record_work, release_work
from csorchestrator.ci.command_line import PROVIDERS, SOFTWARE, Work, words
from csorchestrator.ci.promote_work import PromoteWork, StampWork
from csorchestrator.ci.provide_work import ProvideWork
from csorchestrator.ci.system_work import SystemWork, software_data
from csorchestrator.domain.cscmake_build import CsCMakeBuild
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Package
from csorchestrator.domain.packaging import DeploymentStep, PackageStep, RecordStep, ReleaseStep, release_folder
from csorchestrator.domain.plan import Selected, resolve_need
from csorchestrator.domain.provide_step import ProvideStep
from csorchestrator.domain.providing import shared, wanted_data
from csorchestrator.domain.quality_step import QualityStep
from csorchestrator.domain.release import Where, release_tag
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.system_step import SystemStep
from csorchestrator.domain.workspace import Area

UPLOAD = "actions/upload-artifact@v7"
DOWNLOAD = "actions/download-artifact@v8"
PART_DAYS = "7"
"""How long a variant's part is kept: for the release job, and to run that job again."""
NEEDS = frozenset({RunnerNeed.CSORCHESTRATOR})
THERE = Places(WORKSPACE.joinpath, PurePosixPath("."), Where.GITHUB)
"""A runner: the project's repository in the job's working folder, the workspace in it."""
THIS_REPOSITORY = "${{ github.server_url }}/${{ github.repository }}"
CANDIDATE = "candidate"
"""The folder of a release under its candidate's version, beside the one assembled."""
NOTES = "notes.md"
"""The notes of the GitHub release, beside its folder."""
EXPECTED = "EXPECTED"
HEADERS = "headers"
"""The matrix field of a variant that makes the headers packages: the system they are for."""
SHORT = "short"
"""The matrix field of a variant's short name: the build folders of a project on csCMake's short layouts."""
SYSTEM, APT = "system_packages", "apt"
"""The matrix fields of a variant with a system step, and of the packages its own repositories need."""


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


def deployment_fragment(step: DeploymentStep, context: GitHubContext) -> Result[None]:
    work = deployment_work(step, context.info.plan, THERE)
    if work.value is None:
        return Result.failure(work.diagnostics)
    found, fields = work.value, {}
    steps = {e.step.key: e.step for e in context.info.plan.entries}
    key = resolve_need(step.build, step.scope, steps)
    build = steps[key] if key is not None else None
    if isinstance(build, CsCMakeBuild) and build.short_variant is not None:  # one step for every variant
        parts = [matrix_field(SHORT) if part == build.short_variant else part for part in found.build.parts]
        found, fields = replace(found, build=PurePosixPath(*parts)), {SHORT: build.short_variant}
    context.add(_command(f"Archive deployment {step.deployment.name}", found), needs=NEEDS, matrix=fields)
    return Result.success(None)


def record_fragment(step: RecordStep, context: GitHubContext) -> Result[None]:
    work = record_work(step, context.info.plan, THERE)
    if work.value is None:
        return Result.failure(work.diagnostics)
    part = {"overwrite": True, "retention-days": PART_DAYS}  # a job run again replaces its own
    deployments = None if work.value.deployments else ()
    record = replace(
        work.value, packages=None, deployments=deployments
    )  # those made there: one command for every variant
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
    others = any(isinstance(e.step, QualityStep) for e in context.info.plan.selected)
    context.add(_download(step.variants, others), run, released, needs=NEEDS, job=JobKind.RELEASE)
    tag = release_tag(step.version)
    context.add(*_publish(step, work.value.out), needs=NEEDS, job=JobKind.PUBLISH, tag=tag)
    context.add(*_promote(step, work.value.out), needs=NEEDS, job=JobKind.PROMOTE, tag=tag)
    return Result.success(None)


def _publish(step: ReleaseStep, folder: PurePath) -> tuple[WorkflowStep, ...]:
    """The release of this run, from its artifact, into the GitHub pre-release of its tag."""
    name = step.folder.name
    fetch = {"name": f"Download artifact {name}", "uses": DOWNLOAD, "with": {"name": name, "path": str(folder)}}
    out = folder.with_name(CANDIDATE)
    stamp = _command(
        "Name it as its tag",
        StampWork(
            release=folder, version=THE_TAGS_VERSION, out=out, notes=out.with_name(NOTES), repository=THIS_REPOSITORY
        ),
    )
    return fetch, stamp, _create(step, THE_TAGS_VERSION, out, "--prerelease")


def _promote(step: ReleaseStep, folder: PurePath) -> tuple[WorkflowStep, ...]:
    """The final release, from its last candidate."""
    work = PromoteWork(
        project=step.project,
        version=step.version,
        repository=THIS_REPOSITORY,
        out=folder,
        notes=folder.with_name(NOTES),
    )
    return _command("Promote the last release candidate", work), _create(step, step.version, folder)


def _create(step: ReleaseStep, version: str, folder: PurePath, *more: str) -> WorkflowStep:
    """The GitHub release of the tag of ``version``, there once every file of ``folder`` is."""
    create = ["gh", "release", "create", release_tag(version), "--verify-tag"]
    create += ["--title", f"{step.project} {version}", "--notes-file", str(folder.with_name(NOTES)), *more]
    return {
        "name": "Publish the GitHub release",
        "shell": "bash",
        "env": {"GH_TOKEN": "${{ github.token }}", "GH_REPO": "${{ github.repository }}"},
        "run": f"{shlex.join(create)} {shlex.quote(str(folder))}/*",
    }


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


def _download(variants: tuple[Variant, ...], others: bool) -> WorkflowStep:
    """Every artifact of the run, each in the folder of its name (``others``: the run has more, the variants' taken by
    what their names share); one alone by its name, in its folder (the action puts a single artifact in ``path``
    itself)."""
    if len(variants) == 1:
        with_ = {"name": variants[0].name, "path": on_runner(release_folder(variants[0]))}
    else:
        with_ = {"path": on_runner(Area.RELEASE.folder)}
        if others:
            with_["pattern"] = os.path.commonprefix([v.name for v in variants]) + "*"
    return {"name": "Download artifacts of all variants", "uses": DOWNLOAD, "with": with_}


def provide_fragment(step: ProvideStep, context: GitHubContext) -> Result[None]:
    """One step for every variant: what each takes is in its data, the same in all (a developer's folder never is)."""
    selected = [e.step for e in context.info.plan.entries if isinstance(e.decision, Selected)]
    planned = [s.wanted for s in selected if isinstance(s, ProvideStep)]
    together = [w for w in planned if shared(w) == shared(step.wanted)]
    *command, _, _ = words(ProvideWork(wanted=step.wanted, workspace=WORKSPACE))  # --providers: from the environment
    run = {
        "name": "Download packages of " + ", ".join(f"{r.name} {r.version}" for r in step.requests),
        "shell": "bash",
        "env": {PROVIDERS: _readable(wanted_data(together))},
        "run": shlex.join(command),
    }
    context.add(run, needs=NEEDS)
    system = next((s for s in selected if isinstance(s, SystemStep) and s.scope == step.scope), None)
    if system is not None:
        _install_system(system, context)
    return Result.success(None)


def system_fragment(step: SystemStep, context: GitHubContext) -> Result[None]:
    """In a variant with providers: after their packages are downloaded (``provide_fragment``), what those need known
    there."""
    selected = [e.step for e in context.info.plan.entries if isinstance(e.decision, Selected)]
    if not any(isinstance(s, ProvideStep) and s.scope == step.scope for s in selected):
        _install_system(step, context)
    return Result.success(None)


def _install_system(step: SystemStep, context: GitHubContext) -> None:
    """One step for every variant: the packages of its own repositories in its matrix entry; their software, each with
    the variants it is for, in the step's environment."""
    assert step.variant is not None
    command = shlex.join(words(SystemWork(variant=step.variant.name, workspace=WORKSPACE)))
    steps = [e.step for e in context.info.plan.entries if isinstance(e.step, SystemStep)]
    if any(s.own.apt for s in steps):
        command += f" --apt {matrix_field(APT)}"  # not quoted: several names, or none
    own = " ".join(dict.fromkeys(p.name for p in step.own.apt))
    software = software_data({s.variant.name: s.own.software for s in steps if s.variant is not None})
    env = {"env": {SOFTWARE: json.dumps(software, indent=2) + "\n"}} if software else {}
    run = {"name": "Install what the builds need of the system", "shell": "bash", **env, "run": command}
    context.add(run, needs=NEEDS, matrix={SYSTEM: "true", **({APT: own} if own else {})})
