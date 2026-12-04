"""Files and folders written whole or not at all (complete or absent): made at a temporary path in the same folder,
then renamed into place."""

import contextlib
import os
import shutil
import stat
import sys
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path


def write_text_atomic(path: Path, text: str) -> None:
    """``path`` holds either its old content or ``text``, never a part of it, whatever stops the process."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _writable_then_retry(function: Callable[[str], object], path: str, _: object) -> None:
    os.chmod(path, stat.S_IWRITE)  # git's objects are read-only: Windows refuses to delete them as they are
    function(path)


def remove_tree(path: Path) -> None:
    """Delete a folder and everything in it, read-only files included; nothing when it is not there."""
    if not path.exists():
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_writable_then_retry)
    else:  # pragma: no cover - Python 3.11 only
        shutil.rmtree(path, onerror=_writable_then_retry)


def replace_folder(new: Path, path: Path) -> None:
    """Put the folder ``new`` at ``path`` (a sibling), replacing what is there: the old one is moved aside, then
    deleted, so that ``path`` is never half-written; a stop at worst leaves the old one aside, never a mix."""
    if path.exists():
        aside = path.with_name(f".{path.name}.old-{uuid.uuid4().hex[:8]}")
        os.replace(path, aside)
        os.replace(new, path)
        remove_tree(aside)
    else:
        os.replace(new, path)


def move_aside(path: Path) -> Path:
    """Rename ``path`` to a hidden sibling, to delete it then: its place is free at once (a rename is instant), and
    what is there is whole or gone, never half deleted. ``OSError`` when it cannot (a file in use on Windows)."""
    aside = path.with_name(f".{path.name}.deleted-{uuid.uuid4().hex[:8]}")
    os.replace(path, aside)
    return aside


def delete_path(path: Path) -> None:
    """Delete a file, a link (not what it points to) or a folder and everything in it; nothing when not there."""
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    else:
        remove_tree(path)


def size_of(path: Path) -> int:
    """The bytes of the files in ``path`` (links not followed); 0 when it cannot be read."""
    if path.is_symlink() or path.is_file():
        try:
            return path.lstat().st_size
        except OSError:
            return 0
    total = 0
    for folder, _, files in os.walk(path):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(folder, name)).st_size
    return total


def describe_size(size: int) -> str:
    """``1.5 GB``, ``12 MB``, ``340 kB``, ``12 B``."""
    for unit, scale in (("GB", 1e9), ("MB", 1e6), ("kB", 1e3)):
        if size >= scale:
            value = size / scale
            return f"{value:.1f} {unit}" if value < 10 else f"{value:.0f} {unit}"
    return f"{size} B"
