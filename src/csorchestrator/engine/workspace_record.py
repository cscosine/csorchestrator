"""The recipe a workspace was made from (plan B14): recorded in ``.csorchestrator/recipe.json`` when a project is
opened on it, so opening the workspace alone finds its project script again, and a workspace is never used by
another project by mistake."""

import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.domain.workspace import STATE_FOLDER

RECORD = Path(STATE_FOLDER) / "recipe.json"


class RecordCode(StrEnum):
    NOT_A_WORKSPACE = "workspace.record.none"
    INVALID = "workspace.record.invalid"
    SCRIPT_GONE = "workspace.record.script-gone"
    ANOTHER_PROJECT = "workspace.record.another-project"
    MOVED = "workspace.record.moved"


class RecordKey(StrEnum):
    SCRIPT = "script"
    RECIPE = "recipe"


@dataclass(frozen=True)
class Recorded:
    script: Path
    recipe: str  # its name, for the developer: the script is what is opened


def read_record(workspace: Path) -> Result[Recorded]:
    """The recipe ``workspace`` was made from; an error when it is no workspace or its script is gone."""
    path = workspace / RECORD
    if not path.is_file():
        return _failure(
            RecordCode.NOT_A_WORKSPACE,
            f"{workspace} is no workspace of csorchestrator (no {RECORD.as_posix()})",
            hint="open the project script instead",
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        recorded = Recorded(Path(data[RecordKey.SCRIPT]), str(data[RecordKey.RECIPE]))
    except (OSError, ValueError, KeyError, TypeError) as e:
        return _failure(RecordCode.INVALID, f"cannot read {path}: {e}", hint="open the project script instead")
    if not recorded.script.is_file():
        return _failure(
            RecordCode.SCRIPT_GONE,
            f"workspace {workspace} was made from {recorded.script}, which is not there any more",
            hint="open the project script where it is now, with this workspace",
        )
    return Result.success(recorded)


def write_record(workspace: Path, script: Path, recipe: str) -> Result[None]:
    """``workspace`` is made from ``script``: recorded. A workspace of another project script that is still there is
    refused; one whose script is gone (the project moved) is taken over, said."""
    script = script.resolve()
    notices: list[Diagnostic] = []
    path = workspace / RECORD
    if path.is_file():
        before = read_record(workspace)
        if before.value is not None and before.value.script.resolve() != script:
            return Result.failure(
                [
                    Diagnostic.error(
                        RecordCode.ANOTHER_PROJECT,
                        f"workspace {workspace} is the one of {before.value.script}, not of {script}",
                        hint="another workspace, or this one emptied first (clean all --history)",
                    )
                ]
            )
        if before.value is None and any(d.code == RecordCode.SCRIPT_GONE for d in before.diagnostics):
            notices.append(Diagnostic.info(RecordCode.MOVED, f"workspace {workspace}: its project is now {script}"))
    data = {RecordKey.SCRIPT.value: str(script), RecordKey.RECIPE.value: recipe}
    text = json.dumps(data, indent=2) + "\n"
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return Result.success(None, notices)


def _failure(code: RecordCode, message: str, hint: str | None = None) -> Result[Recorded]:
    return Result.failure([Diagnostic.error(code, message, hint=hint)])
