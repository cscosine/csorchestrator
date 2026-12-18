"""A smoke test of a deployment (plan D2): a program of it, started once on a machine as a user's, and what says that it
works. Data only: what the recipe says (``Repo.deployment(...).smoke(...)``), what a step runs.

What a run needs beside the deployment is said by requirements, small values that combine (``Env``, ``Files``, ``Apt``,
``Display``, ``SoftwareOpenGL``; ``toolbox.smoke`` makes them): one for a framework is a tuple of these. What is
expected of it, beside its exit code, by assessors: the project's (``Assessor``) and common ones.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PurePosixPath
from typing import assert_never

from csorchestrator.domain.platform import Host

TIMEOUT = 120.0
"""Seconds, when the recipe does not say."""


class Placeholder(StrEnum):
    """Replaced in the arguments of a smoke test and in the values of its environment."""

    FOLDER = "{folder}"
    """The deployment, extracted from its archive."""
    FILES = "{files}"
    """The project's files it requires (``Files``), copied."""
    OUT = "{out}"
    """An empty folder for what the program writes: the one it is started in."""


@dataclass(frozen=True)
class Env:
    """Variables of the program's environment; ``on_runner``: on GitHub only."""

    values: tuple[tuple[str, str], ...]
    on_runner: bool = False


@dataclass(frozen=True)
class Files:
    """Files and folders of the project (relative to it) the deployment does not ship: in ``{files}``, by their
    names."""

    paths: tuple[str, ...]


@dataclass(frozen=True)
class Apt:
    """Packages of Ubuntu, beside those the deployment installs (its ``install-system-packages.sh``)."""

    names: tuple[str, ...]


@dataclass(frozen=True)
class Display:
    """A screen: the session's; on a Linux runner, or without a session, a virtual X server."""


@dataclass(frozen=True)
class SoftwareOpenGL:
    """OpenGL without a GPU, on a Windows runner: Mesa's, as ``library`` next to the program. Elsewhere nothing: the
    machine's own."""

    library: str


Requirement = Env | Files | Apt | Display | SoftwareOpenGL
Requires = Requirement | Sequence["Requires"]
"""One requirement, or several, in any nesting: a helper gives a tuple of them."""


@dataclass(frozen=True)
class Assessor:
    """A function of the project that checks a run: ``function`` of the Python file ``file`` (relative to the project;
    never the recipe, which a runner does not read), given a ``csorchestrator.ci.smoke.SmokeRun``, that returns what is
    wrong, a text each (an empty list: nothing)."""

    file: str
    function: str

    def describe(self) -> str:
        return self.function


@dataclass(frozen=True)
class OutputHas:
    """``text`` is in the output."""

    text: str

    def describe(self) -> str:
        return f"output has {self.text!r}"


@dataclass(frozen=True)
class FileWritten:
    """The file ``name`` of ``{out}`` is there, not empty."""

    name: str

    def describe(self) -> str:
        return f"{self.name} written"


@dataclass(frozen=True)
class OpenGL:
    """The program says ``OpenGL <version>`` in its output, this version or a later one."""

    major: int
    minor: int

    def describe(self) -> str:
        return f"OpenGL {self.major}.{self.minor} or later"


AnyAssessor = Assessor | OutputHas | FileWritten | OpenGL


@dataclass(frozen=True, kw_only=True)
class Needs:
    """What the requirements of a test say together (``combined``)."""

    environment: tuple[tuple[str, str], ...] = ()
    runner_environment: tuple[tuple[str, str], ...] = ()
    """On GitHub only, beside ``environment``."""
    files: tuple[str, ...] = ()
    apt: tuple[str, ...] = ()
    display: bool = False
    software_opengl: str | None = None
    """The name of its library."""


@dataclass(frozen=True, kw_only=True)
class SmokeTest:
    """``command``: a program of the deployment (``bin/app``, without ``.exe``) and its arguments; ``on``: another one
    on a system, or ``None``, not run there. ``exit_code``: the one expected (``None``: any); ``timeout``: in seconds;
    ``clean_environment``: nothing of the caller's to find libraries with; ``clean``: then on a clean machine too.
    ``name``: which one, of a deployment with several."""

    command: tuple[str, ...]
    name: str | None = None
    on: Mapping[Host, tuple[str, ...] | None] = field(default_factory=dict)
    exit_code: int | None = 0
    timeout: float = TIMEOUT
    clean_environment: bool = True
    clean: bool = True
    needs: Needs = Needs()
    assessors: tuple[AnyAssessor, ...] = ()

    def command_on(self, host: Host) -> tuple[str, ...] | None:
        return self.on.get(host, self.command)

    @property
    def of_the_project(self) -> tuple[str, ...]:
        """The files of the project it needs."""
        return (*self.needs.files, *assessor_files(self.assessors))


def assessor_files(assessors: Sequence[AnyAssessor]) -> tuple[str, ...]:
    """The files of the project's own ones, each once."""
    return tuple(dict.fromkeys(a.file for a in assessors if isinstance(a, Assessor)))


_TEST_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_LIBRARY = re.compile(r"[A-Za-z0-9_-]+\.dll")


def flat(requires: Requires) -> tuple[Requirement, ...]:
    if isinstance(requires, Requirement):
        return (requires,)
    return tuple(r for several in requires for r in flat(several))


def combined(requirements: Sequence[Requirement]) -> Needs:
    """What ``requirements`` say together; ``ValueError``: two that do not agree."""
    environment: dict[str, str] = {}
    runner_only: dict[str, bool] = {}
    files: dict[str, str] = {}  # by name: where each is in {files}
    apt: list[str] = []
    display = False
    library: str | None = None
    for requirement in requirements:
        match requirement:
            case Env(values, on_runner):
                for name, value in values:
                    if environment.setdefault(name, value) != value:
                        raise ValueError(f"two values of {name}: {environment[name]!r} and {value!r}")
                    runner_only[name] = on_runner and runner_only.get(name, True)
            case Files(paths):
                for path in paths:
                    name = PurePosixPath(path).name
                    if files.setdefault(name, path) != path:
                        raise ValueError(f"two files named {name}: {files[name]} and {path}")
            case Apt(names):
                apt += names
            case Display():
                display = True
            case SoftwareOpenGL(name):
                if library not in (None, name):
                    raise ValueError(f"two libraries of the software OpenGL: {library} and {name}")
                library = name
            case _:  # pragma: no cover - mypy proves every kind is matched
                assert_never(requirement)
    return Needs(
        environment=tuple((n, v) for n, v in environment.items() if not runner_only[n]),
        runner_environment=tuple((n, v) for n, v in environment.items() if runner_only[n]),
        files=tuple(files.values()),
        apt=tuple(dict.fromkeys(apt)),
        display=display,
        software_opengl=library,
    )


def problem_of(test: SmokeTest) -> str | None:
    """What is wrong with a smoke test as the recipe says it; ``None``: nothing."""
    if test.name is not None and _TEST_NAME.fullmatch(test.name) is None:
        return f"name {test.name!r}: letters, digits, - and _"
    if test.timeout <= 0:
        return f"timeout {test.timeout}: more than 0 seconds"
    environment = (*test.needs.environment, *test.needs.runner_environment)
    wrong = next((name for name, _ in environment if _VARIABLE.fullmatch(name) is None), None)
    if wrong is not None:
        return f"{wrong!r} is not the name of an environment variable"
    library = test.needs.software_opengl
    if library is not None and _LIBRARY.fullmatch(library) is None:
        return f"{library!r} is not the name of a library of Windows, as opengl32.dll"
    written = next((a.name for a in test.assessors if isinstance(a, FileWritten) and not _of_the_project(a.name)), None)
    if written is not None:
        return f"{written!r} is not a file of {Placeholder.OUT.value}: relative to it, with /, without .."
    outside = next((p for p in test.of_the_project if not _of_the_project(p)), None)
    if outside is not None:
        return f"{outside!r} is not a file of the project: relative to its folder, with /, without .."
    commands = [c for c in (test.command, *test.on.values()) if c is not None]
    for command in commands:
        if not command or not _of_the_project(command[0]):
            return f"{command[0] if command else ''!r} is not a program of the deployment: relative to it, as bin/app"
    said = [*(w for c in commands for w in c), *(value for _, value in environment)]
    if not test.needs.files and any(Placeholder.FILES in s for s in said):
        return f"{Placeholder.FILES.value} and no files required (requires=files(...))"
    return None


def _of_the_project(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return bool(parts) and not PurePosixPath(path).is_absolute() and ".." not in parts and "\\" not in path
