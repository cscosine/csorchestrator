"""The checkout step (B12): one git repository in a folder of the workspace, at a ref, by a mode.

The modes, each with one meaning:

- ``update`` (the default): fetch and fast-forward; fails when the checkout is dirty, on another branch, has local
  commits, or cannot fast-forward. Nothing is built that was not asked for without saying so.
- ``keep``: the checkout as it is, never a failure; a warning when it is not what the recipe asks (branch or
  detached, commit, modified files). For iterating on a library. A missing checkout is cloned.
- ``reset``: the files of a fresh clone at the ref, without downloading again what is there (local changes,
  untracked and ignored files, local commits: gone). Destructive: confirmed first.

The extras: ``status`` and ``diff`` (read only), ``reset`` (the ``reset`` mode for one run), ``delete`` (the folder
removed: the next run clones it).

The developer chooses without touching the recipe (``CheckoutChoice``, ``choose_checkouts``): a mode for the whole
run, and per checkout a mode, a ref, a depth, or a folder of their own (``local_path``: used as it is, never cloned
or changed).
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
from csorchestrator.domain.step import DELETE, Action, Step
from csorchestrator.foundation.git import normalise_url


class CheckoutMode(Enum):
    UPDATE = "update"
    KEEP = "keep"
    RESET = "reset"


class Submodules(Enum):
    """Which submodules a checkout brings, besides its own files: ``NONE`` (the default) or ``ALL``; a tuple of
    paths names some (``Checkout.submodules``)."""

    NONE = "none"
    ALL = "all"


SubmoduleChoice = Submodules | tuple[PurePosixPath, ...]
"""``Checkout.submodules``: ``Submodules.NONE``, ``Submodules.ALL``, or the paths of some (relative to the
checkout, each with its own submodules)."""


def describe_submodules(submodules: SubmoduleChoice) -> str:
    """``none``, ``all``, or the paths (``ext/robin_map, ext/x``)."""
    if isinstance(submodules, Submodules):
        return submodules.value
    return ", ".join(str(p) for p in submodules)


class CheckoutSetting(StrEnum):
    """The values of a checkout, by name: in its settings (the run record), in the developer's choices (the keys of
    ``[repos.<id>]``: ``path``, ``ref``, ``mode``, ``depth``), in the views."""

    REPOSITORY = "repository"
    REF = "ref"
    DEPTH = "depth"
    MODE = "mode"
    FOLDER = "folder"
    PATH = "path"
    """One's own checkout, instead of the folder."""
    SUBMODULES = "submodules"


def chosen_by(setting: str) -> str:
    """The choice a setting's origin is the one of: the folder's is the path's (one's own checkout or not); any
    other, its own."""
    return CheckoutSetting.PATH if setting == CheckoutSetting.FOLDER else setting


class CheckoutCode(StrEnum):
    URL = "checkout.url"
    REF = "checkout.ref"
    FOLDER = "checkout.folder"
    DEPTH = "checkout.depth"
    SUBMODULES = "checkout.submodules"
    LOCAL_PATH = "checkout.local-path"
    CHOICE_UNKNOWN = "checkout.choice.unknown"


CHECKOUT = Action(
    name="run", description="clone, or bring the checkout to the ref by its mode", effects=frozenset({Effect.NETWORK})
)
CHECKOUT_RESET_MODE = Action(
    name="run",
    description="the files of a fresh clone at the ref, local work dropped (mode reset)",
    effects=frozenset({Effect.NETWORK, Effect.DESTRUCTIVE}),
)
STATUS = Action(name="status", description="branch, commit, ahead / behind, modified files (read only)")
DIFF = Action(name="diff", description="the local changes: status, stat, then the diff (read only)")
RESET = Action(
    name="reset",
    description="the files of a fresh clone at the ref: local changes, untracked files and local commits dropped",
    effects=frozenset({Effect.NETWORK, Effect.DESTRUCTIVE}),
)


@dataclass(frozen=True, kw_only=True)
class Checkout(Step):
    """``url``: SSH, HTTPS, ``file://`` or a local path. ``ref``: a branch, a tag (``refs/heads/…`` / ``refs/tags/…``
    when a name is both) or a full commit id. ``folder``: where, relative to the workspace. ``depth``: a shallow
    clone of that many commits (its submodules too). ``submodules``: which submodules it brings, at the commits the
    ref pins (``update`` and ``reset`` move them there; ``keep`` leaves them as they are). ``secret``: the name of
    the token for a private repository over HTTPS (on GitHub the secret, locally the environment variable of that
    name; never in the URL; its submodules on the same host get it too). ``local_path``: a checkout of the
    developer's (absolute), used instead of ``folder`` as it is: mode ``keep``, never cloned, reset or deleted."""

    url: str
    ref: str
    folder: PurePosixPath
    mode: CheckoutMode = CheckoutMode.UPDATE
    depth: int | None = None
    submodules: SubmoduleChoice = Submodules.NONE
    secret: str | None = None
    local_path: Path | None = None
    group: str | None = "checkout"
    default: Action = CHECKOUT
    extras: tuple[Action, ...] = (STATUS, DIFF, RESET, DELETE)

    concurrent = True  # checkouts do not depend on each other

    def __post_init__(self) -> None:
        if self.default in (CHECKOUT, CHECKOUT_RESET_MODE):  # reset drops local work at every run: confirmed first
            default = CHECKOUT_RESET_MODE if self.mode is CheckoutMode.RESET else CHECKOUT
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
        if isinstance(self.submodules, tuple):
            wrong = [
                p
                for p in self.submodules
                if p.is_absolute() or ".." in p.parts or p in (PurePosixPath(), PurePosixPath("."))
            ]
            if not self.submodules or wrong:
                problems.append(
                    Diagnostic.error(
                        CheckoutCode.SUBMODULES,
                        f"submodules {', '.join(map(str, wrong)) or '()'}: paths inside the checkout",
                        step=self.key,
                        hint="Submodules.ALL, or relative paths without '..', e.g. ext/robin_map",
                    )
                )
        return tuple(problems)

    def settings(self) -> tuple[tuple[str, str], ...]:
        """``repository``, ``ref``, ``depth`` (``full`` or a number), ``mode``, then ``folder`` or ``path`` (one's
        own checkout); ``submodules`` when it brings some."""
        where = (
            (CheckoutSetting.PATH, str(self.local_path))
            if self.local_path is not None
            else (CheckoutSetting.FOLDER, str(self.folder))
        )
        depth = "full" if self.depth is None else str(self.depth)
        settings: tuple[tuple[str, str], ...] = (
            (CheckoutSetting.REPOSITORY, self.url),
            (CheckoutSetting.REF, self.ref),
            (CheckoutSetting.DEPTH, depth),
            (CheckoutSetting.MODE, self.mode.value),
            where,
        )
        if self.submodules is not Submodules.NONE:
            settings += ((CheckoutSetting.SUBMODULES, describe_submodules(self.submodules)),)
        return settings

    def claims(self) -> tuple[Claim, ...]:
        """The same repository, ref, mode and depth in one folder is the same work (done once); anything else there
        is a conflict. A checkout of the developer's writes nothing in the workspace."""
        if self.local_path is not None:
            return ()
        depth = "full" if self.depth is None else f"depth {self.depth}"
        modules = "" if self.submodules is Submodules.NONE else f", submodules {describe_submodules(self.submodules)}"
        what = f"git {normalise_url(self.url).describe()}@{self.ref} ({self.mode.value}, {depth}{modules})"
        return (Claim(Folder(self.folder), what),)


@dataclass(frozen=True, kw_only=True)
class CheckoutChoice:
    """What the developer chooses for one checkout, over the recipe; ``None``: as the recipe says. ``depth``: ``0``
    for the full history. ``recipe_folder``: the recipe's folder, over one's own checkout chosen below (a path has no
    value for "none": this says it; only a session's choice, never saved)."""

    local_path: Path | None = None
    ref: str | None = None
    mode: CheckoutMode | None = None
    depth: int | None = None
    recipe_folder: bool = False

    def over(self, other: "CheckoutChoice") -> "CheckoutChoice":
        """This choice, and ``other``'s where this one says nothing."""
        below = None if self.recipe_folder else other.local_path
        return CheckoutChoice(
            local_path=self.local_path if self.local_path is not None else below,
            ref=self.ref if self.ref is not None else other.ref,
            mode=self.mode if self.mode is not None else other.mode,
            depth=self.depth if self.depth is not None else other.depth,
            recipe_folder=self.recipe_folder,
        )


def choose_checkouts(
    steps: Sequence[Step], *, run_mode: CheckoutMode | None, choices: Mapping[str, CheckoutChoice]
) -> Result[tuple[Step, ...]]:
    """The steps with the developer's choices applied: ``run_mode`` for every checkout, then ``choices`` per step id
    (a ``local_path`` makes the mode ``keep``; a ``depth`` of ``0``, the full history). A choice for a step that is not
    a checkout is an error."""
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
        depth = step.depth if choice.depth is None else (choice.depth or None)
        chosen.append(
            dataclasses.replace(
                step,
                ref=choice.ref if choice.ref is not None else step.ref,
                mode=mode,
                local_path=choice.local_path if choice.local_path is not None else step.local_path,
                depth=depth,
            )
        )
    return Result.success(tuple(chosen))
