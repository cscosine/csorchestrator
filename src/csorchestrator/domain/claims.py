"""Claims: what a step writes, and what it puts there.

Two steps never write the same place with different content (an error, found before anything runs); two steps that
write the same content to the same places are the same work, done once. A step declares its claims
(``Step.claims``); a handler adds what only the run knows (``StepContext.claim``), checked at once.
"""

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.key import StepKey


class ClaimCode(StrEnum):
    CONFLICT = "claim.conflict"


@dataclass(frozen=True)
class Resource(ABC):
    """A place a step writes, relative to the workspace."""

    path: PurePosixPath

    @abstractmethod
    def covers(self, path: PurePosixPath) -> bool: ...

    @abstractmethod
    def describe(self) -> str: ...

    def overlaps(self, other: "Resource") -> bool:
        return self.covers(other.path) or other.covers(self.path)


@dataclass(frozen=True)
class Folder(Resource):
    """A folder and everything in it."""

    def covers(self, path: PurePosixPath) -> bool:
        mine = self.path.parts  # a prefix of the parts: ``path.parents`` is slow, and a plan checks every pair
        return path.parts[: len(mine)] == mine

    def describe(self) -> str:
        return f"folder {self.path}"


@dataclass(frozen=True)
class File(Resource):
    def covers(self, path: PurePosixPath) -> bool:
        return path == self.path

    def describe(self) -> str:
        return f"file {self.path}"


@dataclass(frozen=True)
class Claim:
    """``content`` says what is put there, e.g. ``"git https://github.com/cscosine/csCore@main"``: equal content is
    the same work."""

    resource: Resource
    content: str


class ClaimTable:
    """The claims of a run (or a recipe), each with its step; thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._claims: list[tuple[StepKey, Claim]] = []

    def add(self, step: StepKey, claim: Claim) -> tuple[Diagnostic, ...]:
        """Record ``claim``; an error for each claim of another step it conflicts with."""
        with self._lock:
            conflicts = [
                (other_step, other)
                for other_step, other in self._claims
                if other_step != step and other != claim and other.resource.overlaps(claim.resource)
            ]
            self._claims.append((step, claim))
        return tuple(_conflict(step, claim, other_step, other) for other_step, other in conflicts)


def _conflict(step: StepKey, claim: Claim, other_step: StepKey, other: Claim) -> Diagnostic:
    if claim.resource == other.resource:
        where = f"both write {claim.resource.describe()}"
    else:
        where = f"write {other.resource.describe()} and {claim.resource.describe()}, one inside the other"
    return Diagnostic.error(
        ClaimCode.CONFLICT,
        f"{other_step.describe()!r} and {step.describe()!r} {where}: {other.content!r} and {claim.content!r}",
        step=step,
        hint="a place is written by one step only; steps with the same content there are done once",
    )
