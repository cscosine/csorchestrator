"""What a project releases (plan B13): a package per published repository, said where the repository is declared
(``Repo.publish``), and the deployments it names (``Repo.deployment``). A release (``domain.release``) expects each."""

from dataclasses import dataclass
from enum import Enum

from csorchestrator.domain.system import SystemNeed


class Package(Enum):
    """The kind of a published repository's package."""

    BINARIES = "binaries"
    """Its install folder in every variant and configuration built: libraries, headers, CMake packages."""
    HEADERS = "headers"
    """Headers only: one package for every variant (a header-only library, built in one configuration)."""


class Use(Enum):
    """What a repository needs something for, another repository (``Repo.depends_on``) or a package of the system
    (``Repo.system``): there first whatever the use, which says what its consumers need."""

    BUILD = "build"
    """To be built against: its consumers need it too, transitively (a package of a release: its ``depends``)."""
    BUILD_ONLY = "build-only"
    """To build it, a tool or a library inside it: its consumers do not."""
    TEST = "test"
    """For its tests only: its consumers do not (not in its package's ``depends``; it need not be published)."""
    SOURCE = "source"
    """A repository whose sources its build reads (OpenCV's extra modules): there first, built or not; its consumers do
    not need it."""


@dataclass(frozen=True)
class Published:
    """A repository the project releases: its name, the kind of its package, the repositories of the project it is
    built against and the providers' packages, ``(provider, package)`` (``Repo.depends_on``, ``Use.BUILD``: its
    consumers need them too), what it needs of the system (as them)."""

    repo: str
    package: Package
    depends: tuple[str, ...] = ()
    uses: tuple[tuple[str, str], ...] = ()
    system: tuple[SystemNeed, ...] = ()


@dataclass(frozen=True)
class Deployment:
    """A deployment the project releases: its name (csCMake's ``cs_deployment``), the repository whose build makes it.
    For the machines that run it: no consumer builds against it."""

    name: str
    repo: str

    def named_in(self, project: str) -> str:
        """Its name among those of ``project`` (the name alone is unique in its repository only): its repository
        first, unless it is the project itself."""
        return self.name if self.repo == project else f"{self.repo}-{self.name}"
