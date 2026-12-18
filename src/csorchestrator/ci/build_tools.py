"""The tools a consumer is built with on a clean machine, beside the compiler: CMake and Ninja as their projects publish
them, at one version, each archive checked. Installed by the system instead, they would bring packages of their own,
which could hide one that nobody declared."""

import platform
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from csorchestrator.ci.archive import extract
from csorchestrator.ci.pinned import fetch_pinned
from csorchestrator.domain.platform import Host
from csorchestrator.foundation.cancel import CancellationToken

CMAKE, NINJA = "4.2.9", "1.13.2"
"""CMake: the presets of csCMake need 3.31, Visual Studio 2026 4.2."""
_CMAKE_URL = f"https://github.com/Kitware/CMake/releases/download/v{CMAKE}/cmake-{CMAKE}-"
_NINJA_URL = f"https://github.com/ninja-build/ninja/releases/download/v{NINJA}/"


class Machine(Enum):
    """The processor, as ``platform.machine`` says it on some system."""

    X64 = ("x86_64", "amd64")
    ARM64 = ("aarch64", "arm64")


@dataclass(frozen=True)
class _Tool:
    """An archive, and the folder of the programs in it."""

    url: str
    sha256: str
    programs: str


def _cmake(part: str, sha256: str, programs: str = "bin") -> _Tool:
    folder = part.removesuffix(".tar.gz").removesuffix(".zip")
    return _Tool(_CMAKE_URL + part, sha256, f"cmake-{CMAKE}-{folder}/{programs}")


_CMAKE_MACOS = _cmake(
    "macos-universal.tar.gz",
    "10036dc44a2ad61621eba26a581c45eb9813b942922f9e6b2274a49245db631f",
    "CMake.app/Contents/bin",
)
_NINJA_MACOS = _Tool(
    _NINJA_URL + "ninja-mac.zip", "c99048673aa765960a99cf10c6ddb9f1fad506099ff0a0e137ad8960a88f321b", ""
)
TOOLS = {
    (Host.LINUX, Machine.X64): (
        _cmake("linux-x86_64.tar.gz", "032c03392b348b95462e4efd5c48d453b28e4d78377780493a73f721f12db976"),
        _Tool(_NINJA_URL + "ninja-linux.zip", "5749cbc4e668273514150a80e387a957f933c6ed3f5f11e03fb30955e2bbead6", ""),
    ),
    (Host.LINUX, Machine.ARM64): (
        _cmake("linux-aarch64.tar.gz", "8f66a137966c4998141b0604ceba0cbe8bc2f44857f4e0618f788d166a7e228c"),
        _Tool(
            _NINJA_URL + "ninja-linux-aarch64.zip",
            "fd2cacc8050a7f12a16a2e48f9e06fca5c14fc4c2bee2babb67b58be17a607fc",
            "",
        ),
    ),
    (Host.MACOS, Machine.ARM64): (_CMAKE_MACOS, _NINJA_MACOS),
    (Host.MACOS, Machine.X64): (_CMAKE_MACOS, _NINJA_MACOS),
    (Host.WINDOWS, Machine.X64): (
        _cmake("windows-x86_64.zip", "3e783525706b5617d54dcfcba92490dc6643e96e724810199e0e3e802d6ce423"),
        _Tool(_NINJA_URL + "ninja-win.zip", "07fc8261b42b20e71d1720b39068c2e14ffcee6396b76fb7a795fb460b78dc65", ""),
    ),
}
"""The digests GitHub lists for the assets: another version has others."""


def build_tools(
    host: Host, folder: Path, token: CancellationToken, say: Callable[[str], object]
) -> tuple[Path, ...] | str:
    """The folders of the programs, extracted in ``folder``; or why not. The archives are kept in the machine's
    temporary folder, for the next one."""
    name = platform.machine().lower()
    machine = next((m for m in Machine if name in m.value), None)
    tools = TOOLS.get((host, machine)) if machine is not None else None
    if tools is None:
        return f"no CMake and Ninja for a {host.value} machine {name}"
    found = []
    for tool in tools:
        archive = Path(tempfile.gettempdir()) / "csorchestrator-tools" / Path(tool.url).name
        problem = fetch_pinned(tool.url, tool.sha256, archive, token, say)
        if problem is not None:
            return problem.message
        target = folder / archive.name.removesuffix(".zip").removesuffix(".tar.gz")
        wrong = extract(archive, target)
        if wrong is not None:
            return wrong
        programs = target / tool.programs
        for program in programs.iterdir():
            program.chmod(0o755)  # a zip does not say it
        found.append(programs)
    return tuple(found)
