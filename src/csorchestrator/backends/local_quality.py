"""The local handler of ``QualityStep``: the checks of a build made before (``ci.quality_work``, the runner's code). The
clang-tidy the project pins is looked for before anything runs: in the project's ``.venv``, else on the ``PATH``."""

import shlex
from pathlib import Path

from csorchestrator.backends.backend import Places
from csorchestrator.backends.local import LocalContext
from csorchestrator.backends.quality import build_of, pinned_clang_tidy
from csorchestrator.ci.quality_work import CLANG_TIDY, QualityCode, QualityWork, find_clang_tidy, make_quality
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.quality import Check
from csorchestrator.domain.quality_step import QualityStep
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Step


def _tools(project: Path) -> Path:
    return project / ".venv" / "bin"  # the checks run on Linux only


def check_quality(step: Step, places: Places) -> tuple[Diagnostic, ...]:
    assert isinstance(step, QualityStep)
    if Check.TIDY not in step.checks:
        return ()
    pinned = pinned_clang_tidy(places.project)
    if pinned.value is None or places.project is None:
        return pinned.diagnostics
    tools = _tools(places.project)
    if find_clang_tidy(pinned.value, tools) is not None:
        return ()
    install = shlex.join([str(tools / "python"), "-m", "pip", "install", f"{CLANG_TIDY}=={pinned.value}"])
    if not (tools / "python").exists():
        install = f"{shlex.join(['python3', '-m', 'venv', str(tools.parent)])} && {install}"
    message = f"clang-tidy {pinned.value}, the version the project pins, is not in {tools} nor on the PATH"
    hint = f"install it, then run again:\n\n{install}\n"
    return (Diagnostic.error(QualityCode.CLANG_TIDY, message, hint=hint),)


def run_quality(step: QualityStep, context: LocalContext) -> Result[None]:
    assert step.variant is not None
    build, checkout = build_of(step, context.info.plan)
    workspace, project = context.info.workspace, context.info.project
    source = workspace / checkout.folder if checkout is not None else project
    (folder,) = build.build_folders(build.configurations())  # a multi-config generator's: one
    if source is None or not (workspace / folder).is_dir():
        message = f"{step.repo} is not built in {step.variant.name}"
        return Result.failure([Diagnostic.error(QualityCode.CONFIGURE, message, step=step.key, hint="build it first")])
    work = QualityWork(
        repo=step.repo,
        variant=step.variant.name,
        source=source,
        build=workspace / folder,
        checks=step.checks,
        clang_tidy=pinned_clang_tidy(project).value if Check.TIDY in step.checks else None,
        tools=_tools(project) if project is not None else None,
    )
    done = make_quality(work, context.info.token, context.output)
    report = workspace / folder / Check.COVERAGE.value / "html" / "index.html"
    if Check.COVERAGE in step.checks and report.is_file():
        context.output(f"coverage report: {report}")
    return done
