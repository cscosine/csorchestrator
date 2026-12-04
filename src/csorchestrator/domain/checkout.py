"""The checkout step (B12): one git repository in a folder of the workspace, at a ref, by a mode.

The modes, each with one meaning:

- ``update`` (the default): fetch and fast-forward; fails when the checkout is dirty, on another branch, has local
  commits, or cannot fast-forward. Nothing is built that was not asked for without saying so.
- ``keep``: the checkout as it is, never a failure; a warning when it is not what the recipe asks (branch or
  detached, commit, modified files). For iterating on a library. A missing checkout is cloned.
- ``clean``: wipe and clone fresh. Destructive: confirmed first.

The extras: ``status`` and ``diff`` (read only), ``clean`` (the ``clean`` mode for one run).
"""

from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import PurePosixPath

from csorchestrator.domain.claims import Claim, Folder
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.step import Action, Step
from csorchestrator.foundation.git import normalise_url


class CheckoutMode(Enum):
    UPDATE = "update"
    KEEP = "keep"
    CLEAN = "clean"


class CheckoutCode(StrEnum):
    URL = "checkout.url"
    REF = "checkout.ref"
    FOLDER = "checkout.folder"
    DEPTH = "checkout.depth"


CHECKOUT = Action(
    name="run", description="clone, or bring the checkout to the ref by its mode", effects=frozenset({Effect.NETWORK})
)
CHECKOUT_CLEAN_MODE = Action(
    name="run",
    description="wipe the checkout and clone it fresh (mode clean)",
    effects=frozenset({Effect.NETWORK, Effect.DESTRUCTIVE}),
)
STATUS = Action(name="status", description="branch, commit, ahead / behind, modified files (read only)")
DIFF = Action(name="diff", description="the local changes: status, stat, then the diff (read only)")
CLEAN = Action(
    name="clean",
    description="wipe the checkout and clone it fresh",
    effects=frozenset({Effect.NETWORK, Effect.DESTRUCTIVE}),
)


@dataclass(frozen=True, kw_only=True)
class Checkout(Step):
    """``url``: SSH, HTTPS, ``file://`` or a local path. ``ref``: a branch, a tag (``refs/heads/…`` / ``refs/tags/…``
    when a name is both) or a full commit id. ``folder``: where, relative to the workspace. ``depth``: a shallow
    clone of that many commits. ``secret``: the name of the token for a private repository over HTTPS (on GitHub
    the secret, locally the environment variable of that name; never in the URL)."""

    url: str
    ref: str
    folder: PurePosixPath
    mode: CheckoutMode = CheckoutMode.UPDATE
    depth: int | None = None
    secret: str | None = None
    default: Action = CHECKOUT
    extras: tuple[Action, ...] = (STATUS, DIFF, CLEAN)

    def __post_init__(self) -> None:
        if self.mode is CheckoutMode.CLEAN and self.default == CHECKOUT:  # wipes at every run: confirmed first
            object.__setattr__(self, "default", CHECKOUT_CLEAN_MODE)

    def validate(self) -> tuple[Diagnostic, ...]:
        problems = []
        if not self.url.strip():
            problems.append(Diagnostic.error(CheckoutCode.URL, "no repository URL", step=self.key))
        if not self.ref.strip():
            problems.append(Diagnostic.error(CheckoutCode.REF, "no ref: a branch, a tag or a commit id", step=self.key))
        if (
            self.folder.is_absolute()
            or ".." in self.folder.parts
            or self.folder in (PurePosixPath(), PurePosixPath("."))
        ):
            problems.append(
                Diagnostic.error(
                    CheckoutCode.FOLDER,
                    f"folder {str(self.folder)!r} is not a folder inside the workspace",
                    step=self.key,
                    hint="a relative path without '..', e.g. src/csCore",
                )
            )
        if self.depth is not None and self.depth < 1:
            problems.append(Diagnostic.error(CheckoutCode.DEPTH, f"depth {self.depth}: at least 1", step=self.key))
        return tuple(problems)

    def claims(self) -> tuple[Claim, ...]:
        """The same repository, ref, mode and depth in one folder is the same work (done once); anything else there
        is a conflict."""
        depth = "full" if self.depth is None else f"depth {self.depth}"
        what = f"git {normalise_url(self.url).describe()}@{self.ref} ({self.mode.value}, {depth})"
        return (Claim(Folder(self.folder), what),)
