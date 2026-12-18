"""The handlers of ``CommandBuild``: its commands run here, one after the other, the folders absolute; a workflow step
each on a runner (``qt6: configure``), started by bash, the folders from ``$GITHUB_WORKSPACE``."""

import re
import shlex
import shutil
from enum import StrEnum
from pathlib import Path, PurePosixPath

from csorchestrator.backends.backend import Places, StepContext
from csorchestrator.backends.github import WORKSPACE, GitHubContext, RunnerNeed, matrix_field
from csorchestrator.backends.github_release import SHORT
from csorchestrator.backends.local import LocalContext
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.command_build import BuildPlace, CommandBuild, StartIn
from csorchestrator.domain.cscmake_build import BUILD_PREFIX, FromCheckout, TheProject, source_step
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Step

_PLACES = re.compile("|".join(re.escape(place) for place in BuildPlace))
RUNNER_FOLDER = r"${GITHUB_WORKSPACE//\\//}"
"""The job's working folder, absolute; read by bash, with ``/`` on Windows too, as here: CMake takes no other."""


class CommandRunCode(StrEnum):
    TOOL = "commands.tool"
    SOURCE = "commands.source"


def _named(step: CommandBuild) -> tuple[PurePosixPath, PurePosixPath]:
    """The build and the install folders, in the workspace."""
    build, install = step.build_folder, step.install_folder
    assert build is not None and install is not None  # named before the plan, in a variant
    return build, install


def _source(step: CommandBuild, context: StepContext) -> PurePosixPath | None:
    """The folder of its checkout, in the workspace; ``None``: the project itself."""
    match step.source:
        case TheProject():
            return None
        case FromCheckout() as source:
            found = source_step([e.step for e in context.info.plan.entries], source, step)
            assert isinstance(found, Checkout)  # validated with the plan
            return found.folder


def check_commands(step: Step, places: Places) -> tuple[Diagnostic, ...]:
    """The programs of this machine it starts (not the ones of its own folders)."""
    assert isinstance(step, CommandBuild)
    programs = dict.fromkeys(c.words[0] for c in step.commands if _PLACES.search(c.words[0]) is None)
    return tuple(
        Diagnostic.error(
            CommandRunCode.TOOL,
            f"{program} is not installed (not found on PATH): {step.label} cannot be built",
            step=step.key,
        )
        for program in programs
        if shutil.which(program) is None
    )


def run_commands(step: CommandBuild, context: LocalContext) -> Result[None]:
    workspace, in_workspace = context.info.workspace, _source(step, context)
    source = context.info.project if in_workspace is None else workspace / in_workspace
    if source is None or not source.is_dir():
        message = f"{step.source.describe()} is not there{f' ({source})' if source else ''}"
        hint = "run its checkout first"
        return Result.failure([Diagnostic.error(CommandRunCode.SOURCE, message, step=step.key, hint=hint)])
    build, install = (workspace / folder for folder in _named(step))
    configured = build.is_dir() and any(build.iterdir())
    for folder in (build, install):
        folder.mkdir(parents=True, exist_ok=True)
    places = {
        BuildPlace.SOURCE: source,
        BuildPlace.BUILD: build,
        BuildPlace.INSTALL: install,
        BuildPlace.PROJECT: context.info.project or workspace,  # a recipe's script is in a project
    }
    for command in step.commands_of(context.action, configured=configured):
        program, *arguments = (
            _PLACES.sub(lambda m: places[BuildPlace(m[0])].resolve().as_posix(), word) for word in command.words
        )
        context.output(shlex.join((program, *arguments)))
        found = shutil.which(program) or program
        done = context.run([str(Path(found)), *arguments], cwd=source if command.start_in is StartIn.SOURCE else build)
        if not done.ok:
            return done
    return Result.success(None)


def commands_fragment(step: CommandBuild, context: GitHubContext) -> Result[None]:
    in_workspace, (build, install) = _source(step, context), _named(step)
    fields: dict[str, str] = {}
    if step.short_variant is not None:  # one step for every variant
        build = PurePosixPath(*(matrix_field(SHORT) if part == step.short_variant else part for part in build.parts))
        fields = {SHORT: step.short_variant}
    source = PurePosixPath(".") if in_workspace is None else WORKSPACE / in_workspace
    places = {
        BuildPlace.SOURCE: source,
        BuildPlace.BUILD: WORKSPACE / build,
        BuildPlace.INSTALL: WORKSPACE / install,
        BuildPlace.PROJECT: PurePosixPath("."),
    }
    of_the_project = in_workspace is None or any(BuildPlace.PROJECT in w for c in step.commands for w in c.words)
    for command in step.commands_of(context.action, configured=False):
        line = " ".join(_quoted(word, places) for word in command.words)
        folder = source if command.start_in is StartIn.SOURCE else places[BuildPlace.BUILD]
        context.add(
            {
                "name": f"{step.id.removeprefix(BUILD_PREFIX)}: {command.phase.value}",
                "shell": "bash",
                # not working-directory: the build folder is not there before its first command
                "run": f'mkdir -p "{folder}"\ncd "{folder}"\n{line}\n',
            },
            needs=frozenset({RunnerNeed.PROJECT}) if of_the_project else frozenset(),
            matrix=fields,
        )
    return Result.success(None)


def _quoted(word: str, places: dict[BuildPlace, PurePosixPath]) -> str:
    """``word`` for bash: as it is, but for its folders, which bash makes absolute."""
    parts, at = [], 0
    for found in _PLACES.finditer(word):
        parts += [word[at : found.start()], f'"{RUNNER_FOLDER}/{places[BuildPlace(found[0])]}"']
        at = found.end()
    parts.append(word[at:])
    return "".join(p if i % 2 else (shlex.quote(p) if p else "") for i, p in enumerate(parts)) or "''"
