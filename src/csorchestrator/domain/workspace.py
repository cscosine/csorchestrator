"""The folders of a workspace, as csCMake's layouts name them (plan B14): one place for each name."""

from enum import Enum
from pathlib import PurePosixPath


class Area(Enum):
    """The folders of a workspace that hold one kind of output each."""

    SRC = "src"
    """The checkouts: ``src/<name>`` (csCMake's ``src`` layout)."""
    LIBS = "libs"
    BUILD = "build"
    INSTALL = "install"
    DEPLOY = "deploy"

    @property
    def folder(self) -> PurePosixPath:
        return PurePosixPath(self.value)


CSCMAKE = PurePosixPath("csCMake")
"""Where every csCMake layout but ``env`` finds csCMake: ``<workspace>/csCMake``."""

STANDALONE_WORKSPACE = "_csw"
"""The workspace of csCMake's ``standalone`` layout, in the project folder: csorchestrator's default workspace."""

STATE_FOLDER = PurePosixPath(".csorchestrator")
"""csorchestrator's own folder in a workspace: the runs, the bug reports, the recipe it was made from."""
