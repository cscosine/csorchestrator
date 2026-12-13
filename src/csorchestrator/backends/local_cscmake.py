"""The local handler of ``CsCMakeBuild``: its commands (``domain.cscmake_build.commands``) run in the source folder.

Checked before the run (what is known then): ``cmake`` and ``ctest`` found; for the project itself, the workspace is
``<project>/_csw`` (where csCMake's ``standalone`` layout looks) and the project includes that layout. Checked when
the step runs (a checkout may only be there by then): the source folder there, csCMake in ``<workspace>/src/csCMake``,
the source's layout the one its place needs.
"""

import json
import shlex
import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath

from csorchestrator.backends.backend import Places
from csorchestrator.backends.local import LocalContext
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.cscmake_build import (
    CACHE,
    LAYOUT_FOLDER,
    PROJECT_SETUP,
    SHORT_LAYOUTS,
    CsCMakeBuild,
    FromCheckout,
    Layout,
    TheProject,
    Tool,
    commands,
    source_step,
)
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Step
from csorchestrator.domain.workspace import CSCMAKE, STANDALONE_WORKSPACE


class CsCMakeRunCode(StrEnum):
    TOOL = "cscmake.tool"
    NO_PROJECT = "cscmake.project.none"
    WORKSPACE = "cscmake.workspace"
    SOURCE_MISSING = "cscmake.source.missing"
    NOT_CSCMAKE = "cscmake.not-cscmake"
    LAYOUT = "cscmake.layout"
    CSCMAKE_MISSING = "cscmake.cscmake.missing"


def launcher(tool: Tool) -> tuple[str, ...] | None:
    """How to start the tool on this machine: its executable on ``PATH``; ``None``: not found."""
    found = shutil.which(tool.value)
    return None if found is None else (found,)


@dataclass(frozen=True)
class Included:
    """The csCMake layout a project includes, by its name: one a build supports (``Layout``) or another of csCMake's
    (``env``)."""

    name: str

    def is_(self, layout: Layout) -> bool:
        return self.name == layout.value


def read_layout(source: Path) -> Included | str:
    """The csCMake layout ``source`` includes in its ``csCMakeProjectSetup.json``, or defines itself; else why there
    is none."""
    path = source / PROJECT_SETUP
    try:
        setup = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return f"no {PROJECT_SETUP} in {source}: not a csCMake project"
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        return f"cannot read {path}: {e}"
    includes = setup.get("include", []) if isinstance(setup, dict) else []
    for include in includes if isinstance(includes, list) else []:
        if not isinstance(include, str):
            continue
        included = PurePosixPath(include.replace("\\", "/"))
        if included.parent.parts[-len(LAYOUT_FOLDER) :] == LAYOUT_FOLDER:
            return Included(included.stem)
    own = _own_layout(setup)
    return own if own is not None else f"{path} includes no csCMake layout"


OWN_SETUP = "cscmake-project-setup"
"""The configure preset a layout defines: a project that sets values of its own (a fork) defines it itself."""
WORKSPACE_ROOTS = {
    "${sourceParentDir}/..": "src",
    "${sourceDir}/_csw": "standalone",
    "$penv{CSCMAKE_WORKSPACE_ROOT}": "env",
}
"""csCMake's layouts by their ``CSCMAKE_WORKSPACE_ROOT``; the ``-short`` ones by their ``CSCMAKE_BUILD_SUB_DIR``."""
SHORT_SUB_DIR = "$env{CSCMAKE_CSV1_SUB_DIR_SHORT}"


def _own_layout(setup: object) -> Included | None:
    """The layout a project defines itself (its own ``cscmake-project-setup``, as csCMake's layouts do): the one of
    csCMake with the same workspace root and build folder names."""
    presets = setup.get("configurePresets", []) if isinstance(setup, dict) else []
    for preset in presets if isinstance(presets, list) else []:
        if not isinstance(preset, dict) or preset.get("name") != OWN_SETUP:
            continue
        environment = preset.get("environment", {})
        root = environment.get("CSCMAKE_WORKSPACE_ROOT") if isinstance(environment, dict) else None
        name = WORKSPACE_ROOTS.get(str(root).replace("\\", "/").rstrip("/")) if isinstance(root, str) else None
        if name is None:
            return None
        short = environment.get("CSCMAKE_BUILD_SUB_DIR") == SHORT_SUB_DIR
        return Included(f"{name}-short" if short else name)
    return None


def _layout_problem(step: CsCMakeBuild, source: Path) -> Diagnostic | None:
    found = read_layout(source)
    expected = step.layout
    if isinstance(found, str):
        return Diagnostic.error(CsCMakeRunCode.NOT_CSCMAKE, found, step=step.key)
    if found.is_(expected):
        return None
    hint = f"its {PROJECT_SETUP} includes the {expected.value!r} layout of csCMake"
    if any({found.name, expected.value} == {long.value, short.value} for long, short in SHORT_LAYOUTS.items()):
        hint += ", or the recipe says the names of its build folders (CsCMake(folders=BuildFolders.LONG or SHORT))"
    return Diagnostic.error(
        CsCMakeRunCode.LAYOUT,
        f"{step.source.describe()} uses csCMake's {found.name!r} layout: built from {source} it needs"
        f" {expected.value!r}",
        step=step.key,
        hint=hint,
    )


def check_cscmake(step: Step, places: Places) -> tuple[Diagnostic, ...]:
    assert isinstance(step, CsCMakeBuild)
    problems = [
        Diagnostic.error(
            CsCMakeRunCode.TOOL,
            f"{tool.value} is not installed (not found on PATH): {step.label} cannot be built",
            step=step.key,
        )
        for tool in Tool
        if launcher(tool) is None
    ]
    match step.source:
        case TheProject():
            if places.project is None:
                problems.append(
                    Diagnostic.error(CsCMakeRunCode.NO_PROJECT, "no project folder: the project cannot be built")
                )
                return tuple(problems)
            expected = (places.project / STANDALONE_WORKSPACE).resolve()
            if places.workspace.resolve() != expected:
                problems.append(
                    Diagnostic.error(
                        CsCMakeRunCode.WORKSPACE,
                        f"the project is built in its workspace {expected} (csCMake's standalone layout), not in"
                        f" {places.workspace}",
                        step=step.key,
                        hint=f"leave --workspace out; to place it elsewhere, make {STANDALONE_WORKSPACE} a link",
                    )
                )
            layout = _layout_problem(step, places.project)
            if layout is not None:
                problems.append(layout)
        case FromCheckout():
            pass  # its checkout may come in this run: checked when the step runs
    return tuple(problems)


def _source(step: CsCMakeBuild, context: LocalContext) -> Path | None:
    match step.source:
        case TheProject():
            return context.info.project
        case FromCheckout() as source:
            found = source_step([e.step for e in context.info.plan.entries], source, step)
            return context.info.workspace / found.folder if isinstance(found, Checkout) else None


def run_cscmake(step: CsCMakeBuild, context: LocalContext) -> Result[None]:
    source = _source(step, context)
    if source is None or not source.is_dir():
        return Result.failure(
            [
                Diagnostic.error(
                    CsCMakeRunCode.SOURCE_MISSING,
                    f"{step.source.describe()} is not there{f' ({source})' if source else ''}",
                    step=step.key,
                    hint="run its checkout first",
                )
            ]
        )
    layout = _layout_problem(step, source)
    if layout is not None:
        return Result.failure([layout])
    cscmake = context.info.workspace / CSCMAKE
    if not cscmake.is_dir():
        return Result.failure(
            [
                Diagnostic.error(
                    CsCMakeRunCode.CSCMAKE_MISSING,
                    f"no csCMake in {cscmake}: the presets of {step.source.describe()} include it from there",
                    step=step.key,
                    hint=f"a step that puts csCMake in {CSCMAKE} before the build (a checkout, needed by it)",
                )
            ]
        )
    workspace = context.info.workspace
    planned = commands(step, context.action, context.configurations, lambda f: (workspace / f / CACHE).is_file())
    assert planned is not None  # the deletes are the backend's
    for command in planned:
        found = launcher(command.tool)
        if found is None:
            return Result.failure(
                [Diagnostic.error(CsCMakeRunCode.TOOL, f"{command.tool.value} is not installed", step=step.key)]
            )
        context.output(shlex.join(command.words))  # what runs, as one would type it
        done = context.run([*found, *command.args], cwd=source)
        if not done.ok:
            return done
    return Result.success(None)
