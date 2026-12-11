"""What a project releases (plan B13): a package per published repository, said where the repository is declared
(``Repo.publish``). Recorded in the recipe; a release (``domain.release``) expects a package of each."""

from dataclasses import dataclass
from enum import Enum


class Package(Enum):
    """The kind of a published repository's package."""

    BINARIES = "binaries"
    """Its install folder in every variant and configuration built: libraries, headers, CMake packages."""
    HEADERS = "headers"
    """Headers only: one package for every variant (a header-only library, built in one configuration)."""


class Use(Enum):
    """What a repository depends on another for (``Repo.depends_on``): both are built first, the use says what its
    consumers need."""

    BUILD = "build"
    """To be built against: its consumers need it too, transitively (a package of a release: its ``depends``)."""
    TEST = "test"
    """For its tests only: its consumers do not (not in its package's ``depends``; it need not be published)."""


@dataclass(frozen=True)
class Published:
    """A repository the project releases: its name, the kind of its package, the repositories of the project it is
    built against and the providers' packages, ``(provider, package)`` (``Repo.depends_on``, ``Use.BUILD``: its
    consumers need them too)."""

    repo: str
    package: Package
    depends: tuple[str, ...] = ()
    uses: tuple[tuple[str, str], ...] = ()
