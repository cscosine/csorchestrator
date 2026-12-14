"""Mesa's software OpenGL for a smoke test on a Windows runner, which has no GPU and no OpenGL above 1.1: the build of
mesa-dist-win, one version, its archive checked."""

import shlex
import tempfile
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import assert_never

from csorchestrator.ci.archive import file_sha256
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.download import Downloaded, DownloadFailed, NotThere, download
from csorchestrator.foundation.process import Exited, Stopped, run_process
from csorchestrator.foundation.stream import Stream

VERSION = "25.2.6"
SHA256 = "4d21205818fb946c3a94ae2552364a1ef14d3f8a907ccd98585907cf536510a5"
"""The digest GitHub lists for the asset: another version has another one."""
URL = f"https://github.com/pal1000/mesa-dist-win/releases/download/{VERSION}/mesa3d-{VERSION}-release-msvc.7z"
OPENGL, GALLIUM = "opengl32.dll", "libgallium_wgl.dll"
"""The library a program loads, and the one it loads by this name."""


class MesaCode(StrEnum):
    DOWNLOAD = "mesa.download"
    ARCHIVE = "mesa.archive"
    STOPPED = "mesa.stopped"


def fetch(token: CancellationToken, say: Callable[[str], object], folder: Path | None = None) -> Result[Path]:
    """The folder with ``OPENGL`` and ``GALLIUM``: ``folder``, by default one of the machine's temporary folder, which
    the next smoke test finds."""
    folder = folder or Path(tempfile.gettempdir()) / f"csorchestrator-mesa-{VERSION}"
    archive = folder / "mesa.7z"
    if not archive.is_file() or file_sha256(archive) != SHA256:
        say(f"downloading {URL}")
        match download(URL, archive, token):
            case Downloaded():
                pass
            case NotThere():
                return _failed(MesaCode.DOWNLOAD, f"Mesa {VERSION} is not at {URL}")
            case DownloadFailed(why=why):
                return _failed(MesaCode.DOWNLOAD, f"cannot download {URL}: {why}")
            case Stopped():
                return _failed(MesaCode.STOPPED, "download stopped on request")
            case other:  # pragma: no cover - every outcome is matched above
                assert_never(other)
        found = file_sha256(archive)
        if found != SHA256:
            return _failed(MesaCode.ARCHIVE, f"{URL}: its sha256 is {found}, expected {SHA256}")
    command = ["7z", "e", str(archive), f"x64/{OPENGL}", f"x64/{GALLIUM}", f"-o{folder}", "-y"]
    lines: list[str] = []

    def on_line(line: str, _: Stream) -> None:
        lines.append(line)

    try:
        outcome = run_process(command, on_line, token)
    except OSError as e:
        return _failed(MesaCode.ARCHIVE, f"cannot run {shlex.join(command)}: {e}")
    match outcome:
        case Stopped():
            return _failed(MesaCode.STOPPED, "stopped on request")
        case Exited(code=code):
            if code != 0 or not all((folder / name).is_file() for name in (OPENGL, GALLIUM)):
                for line in lines:
                    say(line)
                return _failed(MesaCode.ARCHIVE, f"{shlex.join(command)}: exited with code {code}, not extracted")
        case _:  # pragma: no cover - every outcome is matched above
            assert_never(outcome)
    return Result.success(folder)


def _failed(code: MesaCode, message: str) -> Result[Path]:
    return Result.failure([Diagnostic.error(code, message)])
