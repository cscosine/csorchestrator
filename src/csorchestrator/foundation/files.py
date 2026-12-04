"""Files and folders written whole or not at all (complete or absent): made at a temporary path in the same folder,
then renamed into place."""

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
