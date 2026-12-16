"""Opening a project: its project script, its workspace, the session over them (plan B14). The same for the command
line and the UIs' start screens.

The workspace: the one given (``--workspace``, a folder picked), else ``<project>/_csw``, a link to the folder the
developer's file names; never one that is or holds the project folder. A workspace opened alone finds its project
script again by its record (``engine.workspace_record``); a workspace of another project is refused.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from csorchestrator.api.recipe import Recipe
from csorchestrator.application.recipe_file import load_recipe
from csorchestrator.application.session import Session
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.host import HostPlatform
from csorchestrator.domain.result import Result
from csorchestrator.domain.workspace import STANDALONE_WORKSPACE
from csorchestrator.engine.profiles import load_local
from csorchestrator.engine.recent import Recent, remember
from csorchestrator.engine.workspace_link import link_workspace
from csorchestrator.engine.workspace_record import RECORD, read_record, write_record

SCRIPTS = "*_project.py"
"""The project scripts of a folder, by name."""
WORKSPACE = STANDALONE_WORKSPACE  # the default workspace in the project folder: csCMake's standalone layout


class OpeningCode(StrEnum):
    NO_SCRIPT = "open.no-script"
    SEVERAL_SCRIPTS = "open.several-scripts"
    IN_THE_PROJECT = "open.workspace-in-the-project"
    CREATED = "open.workspace-created"


@dataclass(frozen=True)
class Opened:
    session: Session
    script: Path | None  # none: a recipe given by the project script calling main() without its path


def place_workspace(project: Path, chosen: Path | None) -> Result[Path]:
    """``chosen`` (made absolute), else ``<project>/_csw`` (a link when the developer's file says where); its path,
    never resolved through the link (csCMake's presets see the same one)."""
    if chosen is not None:
        workspace = chosen.resolve()
        notices: tuple[Diagnostic, ...] = ()
    else:
        local = load_local(project)
        if local.value is None:
            return Result.failure(local.diagnostics)
        if local.value.workspace is None:
            workspace = project / WORKSPACE
            notices = ()
        else:
            linked = link_workspace(project, local.value.workspace)
            if linked.value is None:
                return linked
            workspace, notices = linked.value, linked.diagnostics
    if workspace == project or workspace in project.parents:
        return Result.failure(
            [
                Diagnostic.error(
                    OpeningCode.IN_THE_PROJECT,
                    f"the workspace {workspace} is or contains the project folder {project}: it would write into the"
                    " sources",
                    hint=f"leave --workspace out ({WORKSPACE} in the project folder) or give a folder outside",
                )
            ]
        )
    return Result.success(workspace, notices)


def project_folder(script: Path | None) -> Path:
    """The script's folder (absolute: commands run inside the workspace), else the current one."""
    return (script.parent if script is not None else Path.cwd()).resolve()


def has_script(workspace: Path | None) -> bool:
    """Whether ``workspace`` was made from a project script (``script_of``)."""
    return workspace is not None and (workspace / RECORD).is_file()


def find_script(folder: Path) -> Result[Path]:
    """The project script of a command that names none: the only one of ``folder`` (``*_project.py``); none or
    several: an error."""
    scripts = sorted(p for p in folder.glob(SCRIPTS) if p.is_file())
    match scripts:
        case [only]:
            return Result.success(only)
        case []:
            code, message = OpeningCode.NO_SCRIPT, f"no project script ({SCRIPTS}) in {folder}"
        case _:
            names = ", ".join(p.name for p in scripts)
            code, message = OpeningCode.SEVERAL_SCRIPTS, f"several project scripts in {folder}: {names}"
    return Result.failure([Diagnostic.error(code, message, hint="name it: --recipe <file>")])


def script_of(script: Path | None, workspace: Path | None) -> Result[Path | None]:
    """The project script: the one given, else the one a workspace given alone was made from."""
    if script is not None or workspace is None:
        return Result.success(script)
    recorded = read_record(workspace.resolve())
    if recorded.value is None:
        return Result.failure(recorded.diagnostics)
    return Result.success(recorded.value.script)


def open_project(
    *, script: Path | None, workspace: Path | None, recipe: Recipe | None = None, host: HostPlatform | None = None
) -> Result[Opened]:
    """The session of a project: its script (or ``recipe``, given by the script itself), its workspace (created when
    missing, its recipe recorded). ``host``: this host's platform (the variants it runs; ``None``: every one). Every
    notice on the way is in the result."""
    found = script_of(script, workspace)
    if found.value is None and recipe is None:
        if found.diagnostics:
            return Result.failure(found.diagnostics)
        return Result.failure([Diagnostic.error(OpeningCode.NO_SCRIPT, "no project script: --recipe <file>")])
    script = found.value
    project = project_folder(script)
    placed = place_workspace(project, workspace)
    if placed.value is None:
        return Result.failure(placed.diagnostics)
    notices = list(placed.diagnostics)
    if recipe is None:
        assert script is not None
        loaded = load_recipe(script)
        if loaded.value is None:
            return Result.failure(loaded.diagnostics)
        recipe = loaded.value
    ws = placed.value
    if not ws.is_dir():
        ws.mkdir(parents=True)
        notices.append(Diagnostic.info(OpeningCode.CREATED, f"workspace {ws} created"))
    if script is not None:
        recorded = write_record(ws, script, recipe.name)
        if recorded.errors:
            return Result.failure([*notices, *recorded.diagnostics])
        notices += recorded.diagnostics
    opened = Session.open(recipe, project, ws, host)
    if opened.value is None:
        return Result.failure([*notices, *opened.diagnostics])
    return Result.success(Opened(opened.value, script), notices)


def remember_opened(opened: Opened) -> None:
    """A project opened in a UI: first in the recent ones (one given without its script: not kept)."""
    if opened.script is not None:
        when = datetime.now().astimezone().isoformat(timespec="seconds")
        remember(Recent(opened.script.resolve(), opened.session.workspace, when))
