"""Opening a place of the workspace in the developer's tools, per system (plan S2i): the file manager, a terminal,
VS Code, the IDE of a build's generator. Each a command found on this host, or ``None`` (the UIs grey it out).

- The file manager: ``explorer`` (Windows), ``open`` (macOS), ``xdg-open`` (Linux).
- A terminal in the folder: Windows Terminal (``wt -d``), else ``cmd``; macOS Terminal (``open -a Terminal``); on
  Linux ``$TERMINAL``, else ``x-terminal-emulator``, ``gnome-terminal``, ``konsole``, ``xterm``. With the project's
  ``.venv`` active (its ``bin`` / ``Scripts`` first on the PATH) when it has one.
- VS Code: the repository's own ``open-code.sh`` / ``open-code.ps1`` (the template's: it writes the build's
  ``.code-workspace`` with the venv and the debugger) with the build's variant as its filter; without one, ``code``.
- The IDE file csCMake's generator leaves in a build folder (Visual Studio's ``.sln`` / ``.slnx``, Xcode's
  ``.xcodeproj``), opened by the system's default application.
"""

import os
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

VENV = ".venv"
OPEN_CODE = "open-code"
IDE_SUFFIXES = (".sln", ".slnx", ".xcodeproj")


class Tool(Enum):
    FOLDER = "folder"
    TERMINAL = "terminal"
    VSCODE = "vscode"
    IDE = "ide"


@dataclass(frozen=True)
class Launch:
    """What to start, where, with what environment (``None``: ours)."""

    command: tuple[str, ...]
    cwd: Path
    env: Mapping[str, str] | None = None


def ide_file(build: Path) -> Path | None:
    """The generator's IDE file in a build folder, if it made one."""
    if not build.is_dir():
        return None
    return next((p for p in sorted(build.iterdir()) if p.suffix in IDE_SUFFIXES), None)


def launch_for(
    tool: Tool, folder: Path, *, project: Path, source: Path | None = None, variant: str | None = None
) -> Launch | None:
    """How ``tool`` opens ``folder`` on this host; ``None``: it is not there. ``source``: the repository a build is of
    (its ``open-code`` script), ``variant``: the build's (the script's filter)."""
    match tool:
        case Tool.FOLDER:
            return _system_open(folder, folder)
        case Tool.TERMINAL:
            return _terminal(folder, project)
        case Tool.VSCODE:
            return _vscode(folder, source, variant)
        case Tool.IDE:
            found = ide_file(folder)
            return _system_open(found, folder) if found is not None else None


def _system_open(target: Path, cwd: Path) -> Launch | None:
    if sys.platform == "win32":
        return Launch(("explorer", str(target)), cwd)
    if sys.platform == "darwin":
        return Launch(("open", str(target)), cwd)
    opener = shutil.which("xdg-open")
    return Launch((opener, str(target)), cwd) if opener is not None else None


def _terminal(folder: Path, project: Path) -> Launch | None:
    env = _with_venv(project)
    if sys.platform == "win32":
        if shutil.which("wt") is not None:
            return Launch(("wt", "-d", str(folder)), folder, env)
        return Launch(("cmd", "/c", "start", "cmd"), folder, env)
    if sys.platform == "darwin":
        return Launch(("open", "-a", "Terminal", str(folder)), folder, env)
    own = os.environ.get("TERMINAL")
    if own and shutil.which(own) is not None:
        return Launch((own,), folder, env)
    for name, options in (
        ("x-terminal-emulator", ()),
        ("gnome-terminal", (f"--working-directory={folder}",)),
        ("konsole", ("--workdir", str(folder))),
        ("xterm", ()),
    ):
        found = shutil.which(name)
        if found is not None:
            return Launch((found, *options), folder, env)
    return None


def _with_venv(project: Path) -> Mapping[str, str] | None:
    """Our environment with the project's venv active; ``None``: it has none."""
    venv = project / VENV
    scripts = venv / ("Scripts" if sys.platform == "win32" else "bin")
    if not scripts.is_dir():
        return None
    env = dict(os.environ)
    env["VIRTUAL_ENV"] = str(venv)
    env["PATH"] = os.pathsep.join([str(scripts), env.get("PATH", "")])
    return env


def _vscode(folder: Path, source: Path | None, variant: str | None) -> Launch | None:
    repository = source if source is not None else folder
    windows = sys.platform == "win32"
    script = repository / f"{OPEN_CODE}.{'ps1' if windows else 'sh'}"
    if script.is_file():
        filter_ = (variant,) if variant is not None else ()
        if windows:
            command = ("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *filter_)
        else:
            command = ("bash", str(script), *filter_)
        return Launch(command, repository)
    code = shutil.which("code")
    return Launch((code, str(repository)), repository) if code is not None else None
