"""The checkout step (B12): one git repository in a folder of the workspace, at a ref, by a mode.

The modes, each with one meaning:

- ``update`` (the default): fetch and fast-forward; fails when the checkout is dirty, on another branch, has local
  commits, or cannot fast-forward. Nothing is built that was not asked for without saying so.
- ``keep``: the checkout as it is, never a failure; a warning when it is not what the recipe asks (branch or
  detached, commit, modified files). For iterating on a library. A missing checkout is cloned.
- ``clean``: wipe and clone fresh. Destructive: confirmed first.

The extras: ``status`` and ``diff`` (read only), ``clean`` (the ``clean`` mode for one run).

The developer chooses without touching the recipe (``CheckoutChoice``, ``choose_checkouts``): a mode for the whole
run, and per checkout a mode, a ref, or a folder of their own (``local_path``: used as it is, never cloned or
changed).
"""

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import Path, PurePosixPath

from csorchestrator.domain.claims import Claim, Folder
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.result import Result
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
    LOCAL_PATH = "checkout.local-path"
    CHOICE_UNKNOWN = "checkout.choice.unknown"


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
    the secret, locally the environment variable of that name; never in the URL). ``local_path``: a checkout of the
    developer's (absolute), used instead of ``folder`` as it is: mode ``keep``, never cloned or cleaned."""

    url: str
    ref: str
    folder: PurePosixPath
    mode: CheckoutMode = CheckoutMode.UPDATE
    depth: int | None = None
    secret: str | None = None
    local_path: Path | None = None
    group: str | None = "checkout"
    default: Action = CHECKOUT
    extras: tuple[Action, ...] = (STATUS, DIFF, CLEAN)

    concurrent = True  # checkouts do not depend on each other

    def __post_init__(self) -> None:
        if self.default in (CHECKOUT, CHECKOUT_CLEAN_MODE):  # clean wipes at every run: confirmed first
            default = CHECKOUT_CLEAN_MODE if self.mode is CheckoutMode.CLEAN else CHECKOUT
            object.__setattr__(self, "default", default)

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
        if self.local_path is not None and (not self.local_path.is_absolute() or self.mode is not CheckoutMode.KEEP):
            problems.append(
                Diagnostic.error(
                    CheckoutCode.LOCAL_PATH,
                    f"local path {self.local_path}: an absolute path, used as it is (mode keep)",
                    step=self.key,
                )
            )
        if self.depth is not None and self.depth < 1:
            problems.append(Diagnostic.error(CheckoutCode.DEPTH, f"depth {self.depth}: at least 1", step=self.key))
        return tuple(problems)

    def claims(self) -> tuple[Claim, ...]:
        """The same repository, ref, mode and depth in one folder is the same work (done once); anything else there
        is a conflict. A checkout of the developer's writes nothing in the workspace."""
        if self.local_path is not None:
            return ()
        depth = "full" if self.depth is None else f"depth {self.depth}"
        what = f"git {normalise_url(self.url).describe()}@{self.ref} ({self.mode.value}, {depth})"
        return (Claim(Folder(self.folder), what),)


@dataclass(frozen=True, kw_only=True)
class CheckoutChoice:
    """What the developer chooses for one checkout, over the recipe; ``None``: as the recipe says."""

    local_path: Path | None = None
    ref: str | None = None
    mode: CheckoutMode | None = None

    def over(self, other: "CheckoutChoice") -> "CheckoutChoice":
        """This choice, and ``other``'s where this one says nothing."""
        return CheckoutChoice(
            local_path=self.local_path if self.local_path is not None else other.local_path,
            ref=self.ref if self.ref is not None else other.ref,
            mode=self.mode if self.mode is not None else other.mode,
        )


def choose_checkouts(
    steps: Sequence[Step], *, run_mode: CheckoutMode | None, choices: Mapping[str, CheckoutChoice]
) -> Result[tuple[Step, ...]]:
    """The steps with the developer's choices applied: ``run_mode`` for every checkout, then ``choices`` per step id
    (a ``local_path`` makes the mode ``keep``). A choice for a step that is not a checkout is an error."""
    checkouts = {s.id for s in steps if isinstance(s, Checkout)}
    unknown = sorted(set(choices) - checkouts)
    if unknown:
        return Result.failure(
            Diagnostic.error(
                CheckoutCode.CHOICE_UNKNOWN,
                f"a choice for {step_id!r}, which is not a checkout of the recipe",
                hint="the checkouts: " + (", ".join(sorted(checkouts)) or "none"),
            )
            for step_id in unknown
        )
    chosen: list[Step] = []
    for step in steps:
        if not isinstance(step, Checkout):
            chosen.append(step)
            continue
        choice = choices.get(step.id, CheckoutChoice())
        mode = choice.mode or run_mode or step.mode
        if choice.local_path is not None:
            mode = choice.mode or CheckoutMode.KEEP  # another mode is reported by validate
        chosen.append(
            dataclasses.replace(
                step,
                ref=choice.ref if choice.ref is not None else step.ref,
                mode=mode,
                local_path=choice.local_path if choice.local_path is not None else step.local_path,
            )
        )
    return Result.success(tuple(chosen))
