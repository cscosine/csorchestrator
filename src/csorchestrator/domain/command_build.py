"""A build by commands the recipe gives: a project with a build system of its own (Qt's ``configure``), in one variant
and one configuration. Data only: each command is its words, where ``{source}``, ``{build}``, ``{install}`` (and
``{project}``) are the folders, the same as a csCMake build's::

    build/<variant>/<name>/<configuration>
    install/<variant>/<name>
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import PurePosixPath

from csorchestrator.domain.claims import Claim, Folder
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.cscmake_build import (
    CONFIGURE,
    DELETE_BUILD,
    DELETE_INSTALL,
    BuildSetting,
    Phase,
    SourcedBuild,
)
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.step import DEFAULT_ACTION, DELETE, Action, Deploys, Installed
from csorchestrator.domain.workspace import Area


class BuildPlace(StrEnum):
    """Replaced, in the words of a command, by the folder's absolute path."""

    SOURCE = "{source}"
    BUILD = "{build}"
    INSTALL = "{install}"
    PROJECT = "{project}"
    """The project of the recipe: a script of its own."""


class StartIn(Enum):
    """The folder a command is started in."""

    SOURCE = "source"
    BUILD = "build"


@dataclass(frozen=True)
class BuildCommand:
    """A program and its arguments, as they are: no shell reads them."""

    phase: Phase
    words: tuple[str, ...]
    start_in: StartIn = StartIn.BUILD


class CommandBuildCode(StrEnum):
    VARIANT = "commands.variant"
    EMPTY = "commands.empty"


RUN = Action(name=DEFAULT_ACTION.name, description="every command, in the recipe's order")
BUILD = Action(name="build", description="the build commands (the ones before them first, in a new build folder)")
INSTALL = Action(name="install", description="the build and the install commands")
TEST = Action(name="test", description="the test commands")
_BEFORE = (Phase.PREPARE, Phase.CONFIGURE)


@dataclass(frozen=True, kw_only=True)
class CommandBuild(SourcedBuild):
    """``commands``, in the order they run, for ``configuration``."""

    commands: tuple[BuildCommand, ...]
    configuration: Configuration
    default: Action = RUN
    extras: tuple[Action, ...] = (CONFIGURE, BUILD, INSTALL, TEST, DELETE_BUILD, DELETE_INSTALL, DELETE)

    actions_in_order = True

    @property
    def build_folder(self) -> PurePosixPath | None:
        folder = self._folder(Area.BUILD, self.short_variant)
        return None if folder is None else folder / self.configuration.name

    def configurations(self) -> tuple[Configuration, ...]:
        return (self.configuration,)

    def commands_of(self, action: Action, *, configured: bool) -> tuple[BuildCommand, ...]:
        """``configured``: its build folder is there, not empty."""
        before = () if configured else _BEFORE
        phases = {
            CONFIGURE: _BEFORE,
            BUILD: (*before, Phase.BUILD),
            INSTALL: (*before, Phase.BUILD, Phase.INSTALL),
            TEST: (Phase.TEST,),
        }.get(action)
        return tuple(c for c in self.commands if phases is None or c.phase in phases)

    def validate(self) -> tuple[Diagnostic, ...]:
        problems: list[Diagnostic] = []
        if self.variant is None:
            message = f"{self.key.describe()!r} is not in a build variant"
            problems.append(Diagnostic.error(CommandBuildCode.VARIANT, message, step=self.key))
        if not self.commands or not all(c.words and c.words[0].strip() for c in self.commands):
            problems.append(Diagnostic.error(CommandBuildCode.EMPTY, "no command, or an empty one", step=self.key))
        return tuple(problems)

    def installed(self) -> Installed | None:
        folder = self.install_folder
        return None if folder is None else Installed(folder, self.configurations())

    def deploys(self) -> Deploys | None:
        """Those of csCMake, when the commands are its: ``cs-deployments.json`` in the build folder."""
        folder = self.build_folder
        return None if folder is None else Deploys(folder, self.configurations())

    def claims(self) -> tuple[Claim, ...]:
        build, install = self.build_folder, self.install_folder
        if build is None or install is None or self.variant is None:
            return ()
        what = f"{self.source.describe()} ({self.source_name}) in {self.variant.name}, by the recipe's commands"
        return Claim(Folder(build), what), Claim(Folder(install), f"{what}, installed")

    def deleted_by(self, action: Action, configurations: tuple[Configuration, ...]) -> tuple[Claim, ...] | None:
        folder = {DELETE_BUILD: self.build_folder, DELETE_INSTALL: self.install_folder}.get(action)
        if folder is not None:
            return tuple(c for c in self.claims() if c.resource.path == folder)
        return super().deleted_by(action, configurations)

    def settings(self) -> tuple[tuple[str, str], ...]:
        return (
            (BuildSetting.SOURCE, f"{self.source.describe()} ({self.source_name})"),
            (BuildSetting.VARIANT, self.variant.name if self.variant is not None else ""),
            (BuildSetting.CONFIGURATIONS, self.configuration.name),
            (BuildSetting.CONFIGURE, _joined(self.commands, Phase.CONFIGURE)),
            (BuildSetting.BUILD, str(self.build_folder)),
            (BuildSetting.INSTALL, str(self.install_folder)),
        )


def _joined(commands: Sequence[BuildCommand], phase: Phase) -> str:
    return "; ".join(" ".join(c.words) for c in commands if c.phase is phase)
