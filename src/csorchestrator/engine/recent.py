"""The projects and workspaces the developer opened last, per user (outside any project): the UIs' start screen and
File ▸ Recent (plan B14). A file that cannot be read is an empty list, never an error: it is a convenience."""

import json
import os
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

RECENT_FILE = "recent.json"
KEPT = 10
CONFIG_VARIABLE = "CSORCHESTRATOR_CONFIG_DIR"
"""Where csorchestrator keeps the developer's own files, instead of the system's place for them."""


class RecentKey(StrEnum):
    SCRIPT = "script"
    WORKSPACE = "workspace"
    OPENED = "opened"


@dataclass(frozen=True)
class Recent:
    script: Path
    workspace: Path
    opened: str  # when, ISO 8601


def config_dir() -> Path:
    """csorchestrator's folder of the developer's own files: ``$CSORCHESTRATOR_CONFIG_DIR``, else the system's
    place (``~/.config``, ``~/Library/Application Support``, ``%APPDATA%``)."""
    chosen = os.environ.get(CONFIG_VARIABLE)
    if chosen:
        return Path(chosen)
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "csorchestrator"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "csorchestrator"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "csorchestrator"


def load_recent() -> tuple[Recent, ...]:
    """The last opened first."""
    try:
        data = json.loads((config_dir() / RECENT_FILE).read_text(encoding="utf-8"))
        return tuple(
            Recent(Path(e[RecentKey.SCRIPT]), Path(e[RecentKey.WORKSPACE]), str(e[RecentKey.OPENED])) for e in data
        )
    except (OSError, ValueError, KeyError, TypeError):
        return ()


def remember(entry: Recent) -> None:
    """``entry`` first; the same project and workspace once; the last ``KEPT``. Not written: nothing said."""
    kept = [e for e in load_recent() if (e.script, e.workspace) != (entry.script, entry.workspace)]
    _write((entry, *kept)[:KEPT])


def forget(script: Path, workspace: Path) -> None:
    _write(tuple(e for e in load_recent() if (e.script, e.workspace) != (script, workspace)))


def _write(entries: tuple[Recent, ...]) -> None:
    data = [
        {
            RecentKey.SCRIPT.value: str(e.script),
            RecentKey.WORKSPACE.value: str(e.workspace),
            RecentKey.OPENED.value: e.opened,
        }
        for e in entries
    ]
    try:
        config_dir().mkdir(parents=True, exist_ok=True)
        (config_dir() / RECENT_FILE).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
