"""Software of the system by the scripts of the project that needs it (``domain.system.SystemSoftware``): looked for by
its check, and on a runner installed and checked again; tried more than once, as a download does not always arrive."""

import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import assert_never

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.platform import Host
from csorchestrator.domain.result import Result
from csorchestrator.domain.system import Needed, NeededSoftware
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.process import Exited, Stopped, run_process
from csorchestrator.foundation.stream import Stream

Say = Callable[[str], object]
WAITS = (10.0, 60.0)
"""Seconds before the second and the third try of an install."""


class SoftwareCode(StrEnum):
    MISSING = "system.software-missing"
    NOT_CHECKED = "system.software-not-checked"
    CLASH = "system.software-clash"
    SCRIPT = "system.software-script"
    INSTALL = "system.software-install"
    STOPPED = "system.software-stopped"


@dataclass(frozen=True)
class Looked:
    """What a check found: the software is ``there`` or not, and the last line it said."""

    there: bool
    said: str


def this_host() -> Host:
    return {"win32": Host.WINDOWS, "darwin": Host.MACOS}.get(sys.platform, Host.LINUX)


def clashes(needed: Needed) -> list[Diagnostic]:
    """The software needed at two versions."""
    hint = "one version for a build: the same in the recipe and in its providers"
    return [
        Diagnostic.error(SoftwareCode.CLASH, f"{one.describe()}, and {other.describe()}", hint=hint)
        for one, other in needed.clashes()
    ]


def look(software: NeededSoftware, token: CancellationToken) -> Result[Looked]:
    """The check of ``software``, on a machine of its system."""
    lines: list[str] = []
    with tempfile.TemporaryDirectory() as folder:
        code = _run(software, "check", Path(folder), token, lines.append)
    if code.value is None:
        return Result.failure(code.diagnostics)
    said = next((line.strip() for line in reversed(lines) if line.strip()), "")
    return Result.success(Looked(code.value == 0, said))


def install_software(
    wanted: Sequence[NeededSoftware], token: CancellationToken, say: Say, waits: Sequence[float] = WAITS
) -> Result[None]:
    """On a runner: each that is not there installed, in order (cuDNN after CUDA)."""
    for software in wanted:
        done = _there_or_installed(software, token, say, waits)
        if not done.ok:
            return done
    return Result.success(None)


def _there_or_installed(
    software: NeededSoftware, token: CancellationToken, say: Say, waits: Sequence[float]
) -> Result[None]:
    looked = look(software, token)
    if looked.value is None:
        return Result.failure(looked.diagnostics)
    if looked.value.there:
        say(f"{software.describe()}: there{_after(looked.value)}")
        return Result.success(None)
    say(f"{software.describe()}: to install{_after(looked.value)}")
    why = ""
    for attempt, wait in enumerate((0.0, *waits), start=1):
        if wait:
            say(f"{software.title}: {why}; again in {wait:g} s ({attempt} of {len(waits) + 1})")
            if token.sleep(wait):
                return Result.failure([_stopped()])
        with tempfile.TemporaryDirectory() as folder:
            code = _run(software, "install", Path(folder), token, say)
        if code.value is None:
            return Result.failure(code.diagnostics)
        looked = look(software, token)
        if looked.value is None:
            return Result.failure(looked.diagnostics)
        if code.value == 0 and looked.value.there:
            say(f"{software.title}: installed{_after(looked.value)}")
            return Result.success(None)
        ended = f"its install script ended with {code.value}"
        why = ended if code.value != 0 else f"installed, and its check does not find it{_after(looked.value)}"
    message = f"{software.describe()}: not installed after {len(waits) + 1} times: {why}"
    return Result.failure([Diagnostic.error(SoftwareCode.INSTALL, message)])


def _after(looked: Looked) -> str:
    return f": {looked.said}" if looked.said else ""


def _run(software: NeededSoftware, what: str, folder: Path, token: CancellationToken, say: Say) -> Result[int]:
    """One of the scripts; how it ended."""

    def on_line(line: str, _: Stream) -> None:
        say(line)

    text = software.scripts.check if what == "check" else software.scripts.install
    try:
        outcome = run_process(_command(software.host, _write(folder, what, software, text)), on_line, token)
    except OSError as e:
        return Result.failure([Diagnostic.error(SoftwareCode.SCRIPT, f"{software.title}: cannot run its {what}: {e}")])
    match outcome:
        case Stopped():
            return Result.failure([_stopped()])
        case Exited(code=code):
            return Result.success(code)
        case _:  # pragma: no cover - every outcome is matched above
            assert_never(outcome)


def _stopped() -> Diagnostic:
    return Diagnostic.error(SoftwareCode.STOPPED, "stopped on request")


def write_install(software: NeededSoftware, folder: Path) -> str:
    """The install script in ``folder``, for a developer to read and run: the command, to copy in a terminal."""
    folder.mkdir(parents=True, exist_ok=True)
    command = _command(software.host, _write(folder, "install", software, software.scripts.install))
    return subprocess.list2cmdline(command) if software.host is Host.WINDOWS else shlex.join(command)


def _command(host: Host, file: Path) -> list[str]:
    if host is Host.WINDOWS:
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(file)]
    return ["bash", str(file)]


def _write(folder: Path, what: str, software: NeededSoftware, text: str) -> Path:
    """Strict: the first command that fails ends it. PowerShell 5 reads UTF-8 only when the file says so."""
    windows = software.host is Host.WINDOWS
    file = folder / f"{what}-{software.name}-{software.version}.{'ps1' if windows else 'sh'}"
    first = '$ErrorActionPreference = "Stop"' if windows else "set -euo pipefail"
    content = f"# {what} {software.title}, for {software.by}\n{first}\n{text.strip()}\n"
    file.write_text(content, encoding="utf-8-sig" if windows else "utf-8", newline="\r\n" if windows else "\n")
    return file
