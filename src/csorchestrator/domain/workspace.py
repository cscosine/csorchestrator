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
    RELEASE = "release"
    """The archives and the record of each variant, before a release is made of them: ``release/<variant>``."""
    CONSUMERS = "consumers"
    """What the project's consumers made, built against its packages: never released."""
    DOWNLOADS = "downloads"
    """The providers' releases downloaded, what was needed of each: ``downloads/<project>-<version>``."""

    @property
    def folder(self) -> PurePosixPath:
        return PurePosixPath(self.value)


CSCMAKE = Area.SRC.folder / "csCMake"
"""Where every csCMake layout but ``env`` finds csCMake: ``<workspace>/src/csCMake``, a checkout as any other (the
``src`` layout: beside the project; ``standalone``: in its workspace's ``src``)."""

STANDALONE_WORKSPACE = "_csw"
"""The workspace of csCMake's ``standalone`` layout, in the project folder: csorchestrator's default workspace."""

STATE_FOLDER = PurePosixPath(".csorchestrator")
"""csorchestrator's own folder in a workspace: the runs, the bug reports, the recipe it was made from."""
