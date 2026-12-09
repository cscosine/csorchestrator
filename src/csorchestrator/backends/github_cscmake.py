"""The GitHub handler of ``CsCMakeBuild``: a workflow step per command (``domain.cscmake_build.commands``), on a
fresh runner (no build folder has a cache). The actions that only make sense on a developer's machine (``fresh``,
``clean``, the deletes) fail here. The matrix job of each variant comes with S7."""

import shlex
from enum import StrEnum

from csorchestrator.backends.github import GitHubContext
from csorchestrator.domain.cscmake_build import (
    CLEAN,
    FRESH,
    CsCMakeBuild,
    FromCheckout,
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
    match step.source:
        case TheProject():
            folder = PROJECT_FOLDER
        case FromCheckout() as source:
            found = source_step([e.step for e in context.info.plan.entries], source, step)
            checkout_folder = getattr(found, "folder", None)
            if checkout_folder is None:
                return _error(step, GitHubCsCMakeCode.SOURCE, f"{source.describe()} is not a checkout of the plan")
            folder = str(checkout_folder)
    context.add(
        *(
            {
                "name": f"{step.label}: {shlex.join(command.words)}",
                "shell": "bash",
                "working-directory": folder,
                "run": shlex.join(command.words),
            }
            for command in planned
        )
    )
    return Result.success(None)


def _error(step: CsCMakeBuild, code: GitHubCsCMakeCode, message: str) -> Result[None]:
    return Result.failure([Diagnostic.error(code, message, step=step.key)])
