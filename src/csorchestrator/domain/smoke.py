"""A smoke test of a deployment (plan D2): a program of it, started once on a machine as a user's, and what says that it
works. Data only: what the recipe says (``Repo.deployment(...).smoke(...)``), what a step runs.

What a run needs beside the deployment is said by requirements, small values that combine (``Env``, ``Files``, ``Apt``;
``toolbox.smoke`` makes them): one for a framework is a tuple of these.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PurePosixPath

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
    """Variables of the program's environment."""

    values: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Files:
    """Files and folders of the project (relative to it) the deployment does not ship: in ``{files}``, by their
    names."""

    paths: tuple[str, ...]


@dataclass(frozen=True)
class Apt:
    """Packages of Ubuntu, beside those the deployment says it needs (its ``system-requirements.txt``)."""

    names: tuple[str, ...]


Requirement = Env | Files | Apt
Requires = Requirement | Sequence["Requires"]
"""One requirement, or several, in any nesting: a helper gives a tuple of them."""


@dataclass(frozen=True)
class Assessor:
    """A function of the project that checks a run: ``function`` of the Python file ``file`` (relative to the project;
    never the recipe, which a runner does not read), given a ``csorchestrator.ci.smoke.SmokeRun``, that returns what is
    wrong, a text each (an empty list: nothing)."""

    file: str
    function: str


@dataclass(frozen=True, kw_only=True)
class SmokeTest:
    """``command``: a program of the deployment (``bin/app``, without ``.exe``) and its arguments; ``on``: another one
    on a system, or ``None``, not run there. ``exit_code``: the one expected (``None``: any); ``timeout``: in seconds;
    ``clean_environment``: nothing of the caller's to find libraries with. ``name``: which one, of a deployment with
    several."""

    command: tuple[str, ...]
    name: str | None = None
    on: Mapping[Host, tuple[str, ...] | None] = field(default_factory=dict)
    exit_code: int | None = 0
    timeout: float = TIMEOUT
    clean_environment: bool = True
    environment: tuple[tuple[str, str], ...] = ()
    files: tuple[str, ...] = ()
    apt: tuple[str, ...] = ()
    assessor: Assessor | None = None

    def command_on(self, host: Host) -> tuple[str, ...] | None:
        return self.on.get(host, self.command)

    @property
    def of_the_project(self) -> tuple[str, ...]:
        """The files of the project it needs."""
        return (*self.files, *((self.assessor.file,) if self.assessor is not None else ()))


_TEST_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def flat(requires: Requires) -> tuple[Requirement, ...]:
    if isinstance(requires, Env | Files | Apt):
        return (requires,)
    return tuple(r for several in requires for r in flat(several))


def combined(requirements: Sequence[Requirement]) -> tuple[dict[str, str], tuple[str, ...], tuple[str, ...]]:
    """The environment, the files and the packages of ``requirements``; ``ValueError``: two that do not agree."""
    environment: dict[str, str] = {}
    files: dict[str, str] = {}  # by name: where each is in {files}
    apt: list[str] = []
    for requirement in requirements:
        match requirement:
            case Env(values):
                for name, value in values:
                    if environment.setdefault(name, value) != value:
                        raise ValueError(f"two values of {name}: {environment[name]!r} and {value!r}")
            case Files(paths):
                for path in paths:
                    name = PurePosixPath(path).name
                    if files.setdefault(name, path) != path:
                        raise ValueError(f"two files named {name}: {files[name]} and {path}")
            case Apt(names):
                apt += names
    return environment, tuple(files.values()), tuple(dict.fromkeys(apt))


def problem_of(test: SmokeTest) -> str | None:
    """What is wrong with a smoke test as the recipe says it; ``None``: nothing."""
    if test.name is not None and _TEST_NAME.fullmatch(test.name) is None:
        return f"name {test.name!r}: letters, digits, - and _"
    if test.timeout <= 0:
        return f"timeout {test.timeout}: more than 0 seconds"
    wrong = next((name for name, _ in test.environment if _VARIABLE.fullmatch(name) is None), None)
    if wrong is not None:
        return f"{wrong!r} is not the name of an environment variable"
    outside = next((p for p in test.of_the_project if not _of_the_project(p)), None)
    if outside is not None:
        return f"{outside!r} is not a file of the project: relative to its folder, with /, without .."
    commands = [c for c in (test.command, *test.on.values()) if c is not None]
    for command in commands:
        if not command or not _of_the_project(command[0]):
            return f"{command[0] if command else ''!r} is not a program of the deployment: relative to it, as bin/app"
    said = [*(w for c in commands for w in c), *(value for _, value in test.environment)]
    if not test.files and any(Placeholder.FILES in s for s in said):
        return f"{Placeholder.FILES.value} and no files required (requires=files(...))"
    return None


def _of_the_project(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return bool(parts) and not PurePosixPath(path).is_absolute() and ".." not in parts and "\\" not in path
