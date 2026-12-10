"""The GitHub handler of ``CsCMakeBuild``: its commands (``domain.cscmake_build.commands``) in a workflow step per
configuration, on a fresh runner (no build folder has a cache). The actions that only make sense on a developer's
machine (``fresh``, ``clean``, the deletes) fail here. The variants are the matrix of the job
(``backends.github_workflow``)."""

import shlex
from collections.abc import Sequence
from enum import StrEnum

from csorchestrator.backends.github import GitHubContext
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.cscmake_build import (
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
    match step.source:
        case TheProject():
            folder = PROJECT_FOLDER
        case FromCheckout() as source:
            found = source_step([e.step for e in context.info.plan.entries], source, step)
            if not isinstance(found, Checkout):
                return _error(step, GitHubCsCMakeCode.SOURCE, f"{source.describe()} is not a checkout of the plan")
            folder = str(found.folder)
    context.add(
        *(
            {
                "name": _name(step, group),  # the variant is the matrix's
                "shell": "bash",  # GitHub's: -e, the first failing command ends the step
                "working-directory": folder,
                "run": "\n".join(shlex.join(c.words) for c in group),
            }
            for group in _steps(planned)
        )
    )
    return Result.success(None)


def _steps(planned: Sequence[Command]) -> list[list[Command]]:
    """The commands as workflow steps: each configure a step of its own (``configure debug``; a multi-config
    generator's, of every configuration: ``configure``), then a step per configuration with the rest of its commands
    (``debug``: build, install, test), each with its time and log in GitHub's view. The steps after the configures are
    the same for a single- and a multi-config generator (csCMake names their build, install and test presets alike):
    one matrix job runs both, only the configures each under its condition (``backends.github_workflow``)."""
    configures = [[c] for c in planned if c.phase is Phase.CONFIGURE]
    rest: dict[Configuration | None, list[Command]] = {}
    for command in planned:
        if command.phase is not Phase.CONFIGURE:
            rest.setdefault(command.configuration, []).append(command)
    return [*configures, *rest.values()]


def _name(step: CsCMakeBuild, group: Sequence[Command]) -> str:
    """``build/fmt: configure debug``, ``build/fmt: configure``, ``build/fmt: debug (build, install, test)``."""
    first = group[0]
    if first.phase is Phase.CONFIGURE:
        return f"{step.id}: {first.title}"
    phases = ", ".join(c.phase.value for c in group)
    configuration = first.configuration.name if first.configuration is not None else "every configuration"
    return f"{step.id}: {configuration} ({phases})"


def _error(step: CsCMakeBuild, code: GitHubCsCMakeCode, message: str) -> Result[None]:
    return Result.failure([Diagnostic.error(code, message, step=step.key)])
