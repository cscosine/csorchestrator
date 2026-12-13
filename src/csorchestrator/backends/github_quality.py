"""The GitHub handler of ``QualityStep``: one ``csorchestrator-ci quality`` per repository, in one variant's job, after
its builds and its part of the release. Each runs even when the checks of another repository failed, none when
something before them did: the first as any step, the others when the first one ran (``steps.<FIRST>``). The results are
in the job's summary, the coverage report is an artifact. A failed check fails the job, so there is no release."""

import shlex

from csorchestrator.backends.github import WORKSPACE, GitHubContext, RunnerNeed, WorkflowStep, on_runner
from csorchestrator.backends.github_release import UPLOAD
from csorchestrator.backends.quality import build_of, pinned_clang_tidy
from csorchestrator.ci.command_line import words
from csorchestrator.ci.quality_work import CLANG_TIDY, QualityWork
from csorchestrator.domain.plan import Plan, Selected
from csorchestrator.domain.quality import Check
from csorchestrator.domain.quality_step import QualityStep
from csorchestrator.domain.result import Result

FIRST = "quality"
"""The id of the first workflow step of the checks."""
AFTER_FIRST = f"${{{{ !cancelled() && steps.{FIRST}.outcome != 'skipped' }}}}"
FIELD = "quality"
"""The matrix field of the variant that is checked."""
COVERAGE_PREFIX = "coverage-"


def checked(plan: Plan) -> list[QualityStep]:
    """The quality steps a workflow of ``plan`` runs, in order."""
    selected = [e.step for e in plan.entries if isinstance(e.decision, Selected)]
    return [s for s in selected if isinstance(s, QualityStep) and s.in_workflow]


def quality_fragment(step: QualityStep, context: GitHubContext) -> Result[None]:
    if not step.in_workflow:  # for a developer on that variant
        return Result.success(None)
    assert step.variant is not None
    build, checkout = build_of(step, context.info.plan)
    (folder,) = build.build_folders(build.configurations())
    every = checked(context.info.plan)
    first = step == every[0]
    version = None
    added: list[WorkflowStep] = []
    if any(Check.TIDY in s.checks for s in every):
        pinned = pinned_clang_tidy(context.info.project)
        if pinned.value is None:
            return Result.failure(pinned.diagnostics)
        version = pinned.value
        if first:
            install = shlex.join(["python", "-m", "pip", "install", f"{CLANG_TIDY}=={version}"])
            added.append({"name": f"Install clang-tidy {version}", "shell": "bash", "run": install})
    work = QualityWork(
        repo=step.repo,
        variant=step.variant.name,
        source=WORKSPACE / checkout.folder if checkout is not None else WORKSPACE.parent,
        build=WORKSPACE / folder,
        checks=step.checks,
        clang_tidy=version if Check.TIDY in step.checks else None,
    )
    name = f"{step.repo}: quality ({', '.join(c.value for c in step.checks)})"
    when = {"id": FIRST} if first else {"if": AFTER_FIRST}
    added.append({"name": name, **when, "shell": "bash", "run": shlex.join(words(work))})
    if Check.COVERAGE in step.checks:
        report = {"name": f"{COVERAGE_PREFIX}{step.repo}", "path": on_runner(folder / Check.COVERAGE.value / "html")}
        with_ = {**report, "if-no-files-found": "ignore", "overwrite": True}
        upload = {"name": f"Upload coverage report of {step.repo}", "if": AFTER_FIRST, "uses": UPLOAD, "with": with_}
        added.append(upload)
    needs = {RunnerNeed.CSORCHESTRATOR} | ({RunnerNeed.PROJECT} if checkout is None else set())
    context.add(*added, needs=frozenset(needs), matrix={FIELD: "true"})
    return Result.success(None)
