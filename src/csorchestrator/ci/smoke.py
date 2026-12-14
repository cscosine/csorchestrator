"""What the assessor of a smoke test is given (``toolbox.smoke.Assessor``), and common checks to call in one. Each
returns what is wrong, so they add up::

    from csorchestrator.ci.smoke import SmokeRun, exit_code, opengl

    def starts(run: SmokeRun) -> list[str]:
        return [*exit_code(run, 0), *opengl(run, 3, 3)]

None is needed: ``smoke()`` expects the exit code 0 by itself, and takes the others in the recipe too
(``toolbox.smoke``).
"""

import re
from dataclasses import dataclass
from pathlib import Path

from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.platform import Host

_OPENGL = re.compile(r"\bOpenGL (\d+)\.(\d+)")


@dataclass(frozen=True, kw_only=True)
class SmokeRun:
    """A run of the program, in one configuration. ``output``: its standard output and error, together;
    ``folder``: the deployment; ``files``: the project's files it required; ``out``: the folder it was started in, with
    what it wrote. The folders are gone after the assessor."""

    system: Host
    configuration: Configuration
    exit_code: int
    output: str
    folder: Path
    files: Path
    out: Path


def exit_code(run: SmokeRun, expected: int = 0) -> list[str]:
    """For a test with ``exit_code=None``: otherwise it is checked before the assessors."""
    return [] if run.exit_code == expected else [f"exit code {run.exit_code}, expected {expected}"]


def output_has(run: SmokeRun, text: str) -> list[str]:
    return [] if text in run.output else [f"{text!r} is not in the output"]


def file_written(run: SmokeRun, name: str) -> list[str]:
    """A file of ``out``, not empty."""
    file = run.out / name
    if not file.is_file():
        return [f"{name} not written"]
    return [] if file.stat().st_size else [f"{name} is empty"]


def opengl(run: SmokeRun, major: int, minor: int) -> list[str]:
    """The program says the version of its context, ``OpenGL 4.5`` somewhere in its output: at least this one, each time
    it says one."""
    found = [(int(a), int(b)) for a, b in _OPENGL.findall(run.output)]
    if not found:
        return ["no version of OpenGL in the output (as: OpenGL 4.5)"]
    lowest = min(found)
    return [] if lowest >= (major, minor) else [f"OpenGL {lowest[0]}.{lowest[1]}, expected {major}.{minor} or later"]
