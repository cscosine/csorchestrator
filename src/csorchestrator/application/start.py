"""The start screen's view-model (plan B14): open a project when the UIs start without one, or switch to another.

The recent projects (the last opened first, each its project script and its workspace, and whether they are still
there); a project script opened, in its default workspace or in a folder given; a workspace opened alone (its record
says its project). A failure is the screen's: its problems are shown, nothing is raised. A project opened is the
first of the recent ones then.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from csorchestrator.application.opening import Opened, open_project, remember_opened
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.host import HostPlatform
from csorchestrator.domain.result import Result
from csorchestrator.engine.recent import Recent, forget, load_recent
from csorchestrator.toolbox import host_probe


@dataclass(frozen=True)
class RecentRow:
    entry: Recent
    script_there: bool
    workspace_there: bool  # not there: created again when opened

    @property
    def openable(self) -> bool:
        return self.script_there


@dataclass(frozen=True)
class StartState:
    recent: tuple[RecentRow, ...]
    picked: int | None
    problems: tuple[Diagnostic, ...]  # of the last attempt

    @property
    def can_open_recent(self) -> bool:
        return self.picked is not None and self.recent[self.picked].openable


class StartModel:
    def __init__(self, probe: Callable[[], HostPlatform] | None = None) -> None:
        """``probe``: this host, read when a project is first opened (default: ``toolbox.host_probe``)."""
        self._probe = probe if probe is not None else host_probe.probe
        self._host: HostPlatform | None = None
        self._problems: tuple[Diagnostic, ...] = ()
        self._picked: int | None = None
        self._recent = self._read()
        openable = [i for i, row in enumerate(self._recent) if row.openable]
        self._picked = openable[0] if openable else 0 if self._recent else None  # the first one that can be opened

    def state(self) -> StartState:
        return StartState(recent=self._recent, picked=self._picked, problems=self._problems)

    def pick(self, index: int | None) -> None:
        self._picked = index if index is not None and 0 <= index < len(self._recent) else None

    def open_recent(self) -> Opened | None:
        if self._picked is None:
            return None
        entry = self._recent[self._picked].entry
        return self._opened(open_project(script=entry.script, workspace=entry.workspace, host=self._here()))

    def open_script(self, script: Path, workspace: Path | None = None) -> Opened | None:
        """A project script, in its default workspace (``workspace`` none) or in that folder."""
        return self._opened(open_project(script=script.expanduser(), workspace=_folder(workspace), host=self._here()))

    def open_workspace(self, workspace: Path) -> Opened | None:
        """A workspace alone: the project it was made from."""
        return self._opened(open_project(script=None, workspace=workspace.expanduser(), host=self._here()))

    def _here(self) -> HostPlatform:
        if self._host is None:
            self._host = self._probe()
        return self._host

    def forget_picked(self) -> None:
        if self._picked is None:
            return
        entry = self._recent[self._picked].entry
        forget(entry.script, entry.workspace)
        self._recent = self._read()
        self.pick(min(self._picked, len(self._recent) - 1) if self._recent else None)

    def _opened(self, opened: Result[Opened]) -> Opened | None:
        self._problems = opened.errors
        if opened.value is None:
            return None
        remember_opened(opened.value)
        self._recent = self._read()
        return opened.value

    @staticmethod
    def _read() -> tuple[RecentRow, ...]:
        return tuple(RecentRow(e, e.script.is_file(), e.workspace.is_dir()) for e in load_recent())


def _folder(path: Path | None) -> Path | None:
    return path.expanduser() if path is not None else None
