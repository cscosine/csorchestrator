"""The workspace placed by the developer (plan B14): ``<project>/_csw`` a link to the folder their
``cs-workspace.local.toml`` names (``workspace = "/mnt/big/<project>"``), so the code is on one disk and the large
builds on another while the logical path never changes (csCMake's presets, ``open-code``, hand configures need
nothing).

A symlink, a junction on Windows (no admin rights). A real ``_csw`` with content is refused (it is not moved: the
developer decides where it goes); an empty one is replaced. A link to another folder is pointed at the new one, that
folder left as it is. The ``workspace`` command and the UIs move it (``engine.move_workspace``: emptied first, then
linked, the file written).
"""

import os
import sys
from enum import StrEnum
from pathlib import Path

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.domain.workspace import STANDALONE_WORKSPACE
from csorchestrator.engine.profiles import LOCAL_FILE, LocalKey


class LinkCode(StrEnum):
    TARGET_INVALID = "workspace.link.target-invalid"
    IN_THE_WAY = "workspace.link.in-the-way"
    FAILED = "workspace.link.failed"
    MOVED = "workspace.link.moved"
    MADE = "workspace.link.made"


def is_link(path: Path) -> bool:
    """A symlink, or a Windows junction."""
    return path.is_symlink() or _is_junction(path)


def link_workspace(project: Path, target: Path) -> Result[Path]:
    """``<project>/_csw`` a link to ``target`` (created when missing); the link's path (the workspace every command
    uses). Notices when it is made or moved."""
    link = project / STANDALONE_WORKSPACE
    setting = f"{LocalKey.WORKSPACE} = {str(target)!r} in {LOCAL_FILE}"
    if around_project(project, target):
        return _failure(
            LinkCode.TARGET_INVALID,
            f"{setting}: the workspace would be in the project folder {project}, or hold it",
            hint="a folder outside the project",
        )
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return _failure(LinkCode.TARGET_INVALID, f"{setting}: cannot create {target}: {e}")
    notices: list[Diagnostic] = []
    if is_link(link):
        before = Path(os.path.realpath(link))
        if before == target.resolve():
            return Result.success(link)
        try:
            remove_link(link)
        except OSError as e:
            return _failure(LinkCode.FAILED, f"cannot remove the link {link}: {e}")
        notices.append(
            Diagnostic.info(LinkCode.MOVED, f"workspace {link} -> {target} (it was {before}, left as it is)")
        )
    elif link.exists():
        if not link.is_dir() or any(link.iterdir()):
            return _failure(
                LinkCode.IN_THE_WAY,
                f"{setting}, but {link} is a folder with content",
                hint=f"move its content to {target} and delete {link}, or take {LocalKey.WORKSPACE} out",
            )
        link.rmdir()
    if not notices:
        notices.append(Diagnostic.info(LinkCode.MADE, f"workspace {link} -> {target}"))
    try:
        make_link(link, target)
    except OSError as e:
        return _failure(LinkCode.FAILED, f"cannot link {link} to {target}: {e}")
    return Result.success(link, notices)


def around_project(project: Path, target: Path) -> bool:
    """``target`` is the project folder, in it or holds it: never a workspace's real place."""
    return target == project or project in target.parents or target in project.parents


def remove_link(link: Path) -> None:
    """The link alone taken away, never what it points to."""
    if _is_junction(link):  # a junction: removed as an empty folder is
        os.rmdir(link)
    else:
        link.unlink()


def make_link(link: Path, target: Path) -> None:
    """``link`` (not there) a link to the folder ``target``: a symlink, a junction on Windows."""
    if sys.platform == "win32":  # a junction needs no admin rights, a symlink does
        import _winapi

        _winapi.CreateJunction(str(target.resolve()), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _is_junction(path: Path) -> bool:
    if sys.platform != "win32" or path.is_symlink() or not path.is_dir():
        return False
    isjunction = getattr(os.path, "isjunction", None)  # Python 3.12
    if isjunction is not None:
        return bool(isjunction(path))
    try:  # Python 3.11: a junction reads as a link, a plain folder does not
        os.readlink(path)
    except OSError:
        return False
    return True


def _failure(code: LinkCode, message: str, hint: str | None = None) -> Result[Path]:
    return Result.failure([Diagnostic.error(code, message, hint=hint)])
