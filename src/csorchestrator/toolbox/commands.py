"""A repository built by commands of the recipe, not by csCMake (Qt: its own ``configure``)::

    from csorchestrator.api import BuildCommand, Commands, Variant, commands

    def qt(variant: Variant) -> list[BuildCommand]:
        return [
            commands.configure("{source}/configure", "-release", "-prefix", "{install}"),
            commands.build("cmake", "--build", "."),
            commands.install("cmake", "--install", "."),
        ]

    p.repo("qt6", ref="v6.12.0", url="https://github.com/qt/qt5.git").build(Commands(qt))

``{source}``, ``{build}``, ``{install}``, and ``{project}`` (the recipe's, for a script of its own): the folders,
absolute. The words go to the program as they are, with no shell.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from csorchestrator.domain.command_build import BuildCommand, CommandBuild, StartIn
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.cscmake_build import BuildSource, Phase
from csorchestrator.domain.quality import Check
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.toolbox.cscmake import RELEASE, BuildFolders, short_name

__all__ = ["build", "configure", "install", "prepare", "test"]
"""What of it is public (``csorchestrator.api``), beside the builder the API names itself."""


def prepare(*words: str) -> BuildCommand:
    """Before the configure, in the source folder: its submodules, what it generates there."""
    return BuildCommand(Phase.PREPARE, words, StartIn.SOURCE)


def configure(*words: str) -> BuildCommand:
    """In the build folder, as the next ones."""
    return BuildCommand(Phase.CONFIGURE, words)


def build(*words: str) -> BuildCommand:
    return BuildCommand(Phase.BUILD, words)


def install(*words: str) -> BuildCommand:
    return BuildCommand(Phase.INSTALL, words)


def test(*words: str) -> BuildCommand:
    return BuildCommand(Phase.TEST, words)


@dataclass(frozen=True)
class Commands:
    """The builder (``Repo.build``): ``of`` gives the commands of a variant, in order; ``configuration``: the one they
    build; ``folders``: the variant's name in the build folder, ``BuildFolders.SHORT`` for deep sources on Windows."""

    of: Callable[[Variant], Sequence[BuildCommand]]
    configuration: Configuration = RELEASE
    folders: BuildFolders = BuildFolders.LONG

    @property
    def name(self) -> str:
        return "commands"

    @property
    def requires(self) -> tuple[PurePosixPath, ...]:
        return ()

    @property
    def checks(self) -> tuple[Check, ...]:
        return ()

    def step(
        self, *, id: str, source: BuildSource, variant: Variant, needs: tuple[str, ...], tags: frozenset[str]
    ) -> CommandBuild:
        short = self.folders is BuildFolders.SHORT and variant.platform is not None
        return CommandBuild(
            id=id,
            source=source,
            commands=tuple(self.of(variant)),
            configuration=self.configuration,
            short_variant=short_name(variant.platform) if short and variant.platform is not None else None,
            scope=PerVariant(variant),
            needs=needs,
            tags=tags,
        )
