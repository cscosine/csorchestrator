"""The GitHub handler of ``CsCMakeBuild``: its commands (``domain.cscmake_build.commands``, in the build's order) a
workflow step each (``fmt: configure debug (single-config)``, ``fmt: test release``: what failed, and its time, in
GitHub's view), on a fresh runner (no build folder has a cache). The actions that only make sense on a developer's
machine (``fresh``, ``clean``, the deletes) fail here. The variants are the matrix of the job
(``backends.github_workflow``): the steps after the configures are the same for a single- and a multi-config
generator (csCMake names their build, install and test presets alike), only the configures differ, each under its
condition, its name saying which kind it is for (the other's are skipped)."""

import shlex
from enum import StrEnum

from csorchestrator.backends.github import GitHubContext, RunnerNeed, on_runner
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.cscmake_build import (
    BUILD_PREFIX,
    CLEAN,
    FRESH,
    Command,
    CsCMakeBuild,
    FromCheckout,
    Phase,
    TheProject,
    commands,
    source_step,
)
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result

_LOCAL_ONLY = (FRESH, CLEAN)
"""For a developer's build folder: a runner's is new."""

PROJECT_FOLDER = "."
"""The project itself on a runner: the repository's checkout, the job's working folder."""


class GitHubCsCMakeCode(StrEnum):
    LOCAL_ONLY = "cscmake.github.local-only"
    SOURCE = "cscmake.github.source"


def cscmake_fragment(step: CsCMakeBuild, context: GitHubContext) -> Result[None]:
    planned = commands(step, context.action, context.configurations, lambda _: False)
    if planned is None or context.action in _LOCAL_ONLY:
        return _error(
            step,
            GitHubCsCMakeCode.LOCAL_ONLY,
            f"the {context.action.name!r} action of a build is for a developer's build folder, not a workflow",
        )
    needs: frozenset[RunnerNeed] = frozenset()
    match step.source:
        case TheProject():
            folder = PROJECT_FOLDER
            needs = frozenset({RunnerNeed.PROJECT})
        case FromCheckout() as source:
            found = source_step([e.step for e in context.info.plan.entries], source, step)
            if not isinstance(found, Checkout):
                return _error(step, GitHubCsCMakeCode.SOURCE, f"{source.describe()} is not a checkout of the plan")
            folder = on_runner(found.folder)
    context.add(
        *(
            {
                "name": _name(step, command),  # the variant is the matrix's
                "shell": "bash",
                "working-directory": folder,
                "run": shlex.join(command.words),
            }
            for command in planned
        ),
        needs=needs,
    )
    return Result.success(None)


def _name(step: CsCMakeBuild, command: Command) -> str:
    kind = ""
    if command.phase is Phase.CONFIGURE:
        kind = " (multi-config)" if step.multi_config else " (single-config)"
    return f"{step.id.removeprefix(BUILD_PREFIX)}: {command.title}{kind}"


def _error(step: CsCMakeBuild, code: GitHubCsCMakeCode, message: str) -> Result[None]:
    return Result.failure([Diagnostic.error(code, message, step=step.key)])
