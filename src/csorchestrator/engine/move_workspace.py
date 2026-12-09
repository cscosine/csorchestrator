"""Moving the workspace (plan B14): ``<project>/_csw`` placed in another folder, or back in the project folder. A
move starts the workspace afresh: what it holds is deleted (``clean all``, the run history too: builds hold absolute
paths, nothing is carried), then the link is made, moved or taken away, and the developer's file says the new place
(``workspace = "<folder>"``, or the key taken out; every other line of it kept as it is). The new place must be empty
(or new). The logical path ``<project>/_csw`` never changes: csCMake's presets, ``open-code`` and an open session go
on.

Planned first (nothing touched: every refusal there, the clean's plan for the question), then applied. A checkout
with work found nowhere else stops the move unless named (``discard``), as for a clean. No other csorchestrator may
use the workspace meanwhile: the UIs refuse while a run goes on; another process is the developer's to stop.
"""

import json
import os
import re
from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TypeVar

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.domain.workspace import STANDALONE_WORKSPACE
from csorchestrator.engine.clean import Area, CleanPlan, apply_clean, plan_clean
from csorchestrator.engine.profiles import LOCAL_FILE, LocalKey, parse_local
from csorchestrator.engine.workspace_link import around_project, is_link, make_link, remove_link
from csorchestrator.foundation.files import write_text_atomic

T = TypeVar("T")


class MoveCode(StrEnum):
    ALREADY_THERE = "workspace.move.already-there"
    TARGET_INVALID = "workspace.move.target-invalid"
    NOT_EMPTY = "workspace.move.not-empty"
    KEPT = "workspace.move.kept"
    FILE = "workspace.move.file"
    FAILED = "workspace.move.failed"
    MOVED = "workspace.move.moved"


@dataclass(frozen=True)
class Place:
    """Where a project's workspace is: ``link`` the path every command uses, ``real`` where its content is."""

    link: Path
    real: Path

    @property
    def linked(self) -> bool:
        return self.real != self.link


def place_of(project: Path) -> Place:
    link = project / STANDALONE_WORKSPACE
    return Place(link, Path(os.path.realpath(link)) if is_link(link) else link)


@dataclass(frozen=True)
class MovePlan:
    """A move checked: ``target`` the new place (``place.link`` itself: back in the project folder); ``clean`` what
    is deleted first (``None``: nothing there); ``setting`` the developer's file afterwards (``None``: not
    written)."""

    project: Path
    place: Place
    target: Path
    clean: CleanPlan | None
    setting: str | None

    @property
    def home(self) -> bool:
        return self.target == self.place.link

    @property
    def kept(self) -> bool:
        """Checkouts with work found nowhere else: the move cannot be done (name them to delete them too)."""
        return self.clean is not None and bool(self.clean.kept)

    def lines(self) -> list[str]:
        """What the move does, for the question before it."""
        where = "back in the project folder" if self.home else f"to {self.target}"
        lines = [f"move the workspace {self.place.link} {where}: it starts empty there"]
        if self.clean is not None and (self.clean.doomed or self.clean.kept):
            lines += self.clean.lines()
        if self.place.linked:
            lines.append(f"{self.place.real} is left empty")
        if self.setting is not None:
            lines.append(f"{LOCAL_FILE} says the new place")
        return lines


def plan_move(
    project: Path, target: Path | None, *, discard: Collection[Path] = (), busy: Collection[Path] = ()
) -> Result[MovePlan]:
    """The workspace of ``project`` to ``target`` (``None``: back in the project folder), what it holds deleted first;
    ``discard``, ``busy``: as for ``plan_clean``."""
    place = place_of(project)
    new = place.link if target is None else Path(os.path.abspath(target.expanduser())).resolve()
    if new == place.real:
        where = "in the project folder" if target is None else f"in {new}"
        return _failure(MoveCode.ALREADY_THERE, f"the workspace is already {where}")
    if target is not None:
        if around_project(project, new) or place.real in new.parents or new in place.real.parents:
            return _failure(
                MoveCode.TARGET_INVALID,
                f"{new}: the workspace would be in the project folder or in itself, or hold one of them",
                hint="a folder outside both",
            )
        if new.exists() and not new.is_dir():
            return _failure(MoveCode.TARGET_INVALID, f"{new} is not a folder")
        if new.is_dir() and any(new.iterdir()):
            return _failure(
                MoveCode.NOT_EMPTY, f"{new} is not empty: the workspace starts empty", hint="an empty or a new folder"
            )
    clean = None
    if place.real.is_dir():
        planned = plan_clean(place.link, Area.ALL, history=True, discard=discard, busy=busy)
        if planned.value is None:
            return Result.failure(planned.diagnostics)
        clean = planned.value
    setting = _setting(project, None if target is None else new)
    if setting.errors:
        return Result.failure(setting.diagnostics)
    return Result.success(MovePlan(project, place, new, clean, setting.value))


def apply_move(plan: MovePlan) -> Result[Path]:
    """The plan done: the workspace emptied, the link made, moved or taken away, the developer's file written. The
    workspace's path (never resolved). A failure on the way says where it stopped."""
    link = plan.place.link
    if plan.kept:
        return _failure(
            MoveCode.KEPT,
            f"checkouts in {link} hold work found nowhere else: the workspace cannot move",
            hint="push their work, or name them to delete them too",
        )
    notices: list[Diagnostic] = []
    if plan.clean is not None:
        cleaned = apply_clean(plan.clean)
        if cleaned.value is None:
            return Result.failure([*cleaned.diagnostics, _error(MoveCode.FAILED, f"{link} not moved")])
        notices += cleaned.diagnostics
    try:
        if plan.place.linked:
            remove_link(link)
        elif link.is_dir():
            link.rmdir()  # emptied by the clean
        if plan.home:
            link.mkdir()
        else:
            plan.target.mkdir(parents=True, exist_ok=True)
            make_link(link, plan.target)
    except OSError as e:
        return Result.failure(
            [*notices, _error(MoveCode.FAILED, f"cannot place {link} in {plan.target}: {e}", hint="it is empty")]
        )
    if plan.setting is not None:
        path = plan.project / LOCAL_FILE
        try:
            write_text_atomic(path, plan.setting)
        except OSError as e:
            hint = f"set {LocalKey.WORKSPACE} there by hand (the workspace is in {plan.target})"
            return Result.failure([*notices, _error(MoveCode.FILE, f"cannot write {path}: {e}", hint=hint)])
    where = "the project folder" if plan.home else str(plan.target)
    notices.append(Diagnostic.info(MoveCode.MOVED, f"workspace {link} in {where}, empty"))
    return Result.success(link, notices)


_KEY = re.compile(rf"^\s*{LocalKey.WORKSPACE}\s*=")
_TABLE = re.compile(r"^\s*\[")


def _setting(project: Path, target: Path | None) -> Result[str | None]:
    """The developer's file with ``workspace = "<target>"`` (``None``: the key taken out), the key at its place or
    first in the file (above every table: TOML's top level); ``None``: nothing to write."""
    path = project / LOCAL_FILE
    try:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
    except (OSError, UnicodeDecodeError) as e:
        return _failure(MoveCode.FILE, f"cannot read {path}: {e}")
    lines = text.splitlines(keepends=True)
    first_table = next((i for i, line in enumerate(lines) if _TABLE.match(line)), len(lines))
    at = next((i for i in range(first_table) if _KEY.match(lines[i])), None)
    new = [] if target is None else [f"{LocalKey.WORKSPACE} = {json.dumps(str(target), ensure_ascii=False)}\n"]
    if at is not None:
        lines[at : at + 1] = new
    elif new:
        lines[0:0] = [*new, "\n"] if lines and lines[0].strip() else new
    else:
        return Result.success(None)
    after = "".join(lines)
    parsed = parse_local(after, path)
    if parsed.value is None:  # the file was wrong already: nothing written
        return Result.failure(parsed.diagnostics)
    return Result.success(after)


def _error(code: MoveCode, message: str, hint: str | None = None) -> Diagnostic:
    return Diagnostic.error(code, message, hint=hint)


def _failure(code: MoveCode, message: str, hint: str | None = None) -> Result[T]:
    return Result.failure([_error(code, message, hint)])
