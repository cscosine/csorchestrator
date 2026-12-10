"""What a project releases (plan B13): a package per published repository, said where the repository is declared
(``Repo.publish``). Recorded in the recipe; the release store (S6) makes the archives and the manifest from it."""

from dataclasses import dataclass
from enum import Enum


class Package(Enum):
    """The kind of a published repository's package."""

    BINARIES = "binaries"
    """Its install folder in every variant and configuration built: libraries, headers, CMake packages."""
    HEADERS = "headers"
    """Headers only: one package for every variant (a header-only library, built in one configuration)."""


@dataclass(frozen=True)
class Published:
    """A repository the project releases: its name and the kind of its package."""

    repo: str
    package: Package
