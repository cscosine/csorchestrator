"""The checkouts as they are on disk and what the next run does with them, from the local state only (no network):
``csorchestrator status`` and ``describe``, and the UIs' step details."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from csorchestrator.domain.checkout import Checkout, CheckoutMode, CheckoutSetting, Submodules, describe_submodules
from csorchestrator.domain.step import Step
from csorchestrator.engine.run_record import FROM_RECIPE
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.git import Git, GitFailed, RepoState, is_shallow
from csorchestrator.foundation.process import Stopped


@dataclass(frozen=True, kw_only=True)
class CheckoutState:
    step: Checkout
    path: Path
    state: RepoState | None = None
    """``None``: not checked out, or ``problem``."""
    problem: str | None = None
    tags: tuple[str, ...] = ()
    """The tags at the commit checked out."""
    shallow: bool = False
    at_ref: bool = False
    """On the step's ref as this clone knows it (its branch, or the commit its tag or commit id names)."""
    ref_is_branch: bool = False
    """The step's ref is a branch of the remote, as this clone last fetched it."""
    known_refs: tuple[str, ...] = ()
    """The remote's branches and the tags this clone knows (no network): what a ref field suggests."""


def checkout_states(steps: Sequence[Step], workspace: Path) -> list[CheckoutState]:
    git = Git(CancellationToken())
    states: list[CheckoutState] = []
    for step in steps:
        if not isinstance(step, Checkout):
            continue
        path = step.local_path if step.local_path is not None else workspace / step.folder
        if not (path / ".git").exists():
            states.append(CheckoutState(step=step, path=path))
            continue
        state = git.status(path)
        if isinstance(state, GitFailed | Stopped):
            problem = state.describe() if isinstance(state, GitFailed) else "stopped"
            states.append(CheckoutState(step=step, path=path, problem=problem))
            continue
        short = _short(step.ref)
        tags = git.tags_at(path, state.commit) if state.commit is not None else ()
        requested = git.rev_parse(path, short)
        detached_at_ref = state.branch is None and state.commit is not None and requested == state.commit
        remote_branch = git.rev_parse(path, f"refs/remotes/origin/{short}")
        known = git.known_refs(path)
        states.append(
            CheckoutState(
                step=step,
                path=path,
                state=state,
                tags=tags if isinstance(tags, tuple) else (),
                shallow=is_shallow(path),
                at_ref=state.branch == short or detached_at_ref,
                ref_is_branch=isinstance(remote_branch, str),
                known_refs=known if isinstance(known, tuple) else (),
            )
        )
    return states


def describe_state(checkout: CheckoutState) -> str:
    """``branch main @ 1a2b3c4d5e6f, 2 ahead, 1 behind, 3 modified``; or why there is no state."""
    if checkout.problem is not None:
        return checkout.problem
    state = checkout.state
    if state is None:
        return "not checked out"
    on = f"branch {state.branch}" if state.branch is not None else "detached"
    at = f"{on} @ {state.commit[:12] if state.commit else 'no commit'}"
    if checkout.tags:
        at += " (tag " + ", ".join(checkout.tags) + ")"
    parts = [at]
    if checkout.shallow:
        parts.append("shallow")
    if state.upstream is not None and (state.ahead or state.behind):
        parts.append(f"{state.ahead} ahead, {state.behind} behind")
    parts.append(_modified(state))
    return ", ".join(parts)


class Verdict(Enum):
    """How the next run will go, as far as the local state tells."""

    OK = "ok"
    WARNING = "warning"
    FAILS = "fails"


@dataclass(frozen=True)
class NextRun:
    text: str
    verdict: Verdict = Verdict.OK


def next_run(checkout: CheckoutState) -> NextRun:
    """What the next run does with the checkout, by its mode and what is on disk; a failure when it is certain."""
    step, state = checkout.step, checkout.state
    if step.local_path is not None:
        if state is None:
            return NextRun("fails: not a git checkout", Verdict.FAILS)
        return NextRun("used as it is (your own checkout)")
    if checkout.problem is not None:
        return NextRun(f"git cannot read it: {checkout.problem}", Verdict.FAILS)
    if state is None:
        return NextRun(f"clone {step.ref}, {depth_text(step.depth)}")
    match step.mode:
        case CheckoutMode.KEEP:
            if checkout.at_ref and not state.dirty:
                return NextRun("kept as it is, no network")
            return NextRun(f"kept as it is, no network; a warning: {_where(checkout)}", Verdict.WARNING)
        case CheckoutMode.RESET:
            if state.dirty:
                return NextRun(
                    f"reset to {step.ref}, fetching only what is missing; drops {_modified(state)}", Verdict.WARNING
                )
            return NextRun(f"reset to {step.ref}, fetching only what is missing")
        case CheckoutMode.UPDATE:
            return _update(checkout, state)


class Source(Enum):
    """Where a checkout's value comes from, from the lowest to the highest."""

    RECIPE = FROM_RECIPE
    COMMAND_LINE = "command line"
    PROFILE = "profile"
    LOCAL_FILE = "developer's file"
    HERE = "chosen here"


@dataclass(frozen=True)
class Origin:
    source: Source
    where: str
    """Said to the user: ``recipe``, ``--mode``, ``profile mine``, ``cs-workspace.local.toml``, ``chosen here``."""


RECIPE = Origin(Source.RECIPE, FROM_RECIPE)

Origins = Mapping[str, Origin]
"""Per value of a checkout (``ref``, ``depth``, ``mode``, ``path``): where it comes from; absent: the recipe."""


class ChoiceField(Enum):
    """A value of a checkout the developer chooses."""

    REF = CheckoutSetting.REF.value
    DEPTH = CheckoutSetting.DEPTH.value
    MODE = CheckoutSetting.MODE.value
    PATH = CheckoutSetting.PATH.value


EVERY_FIELD = frozenset(ChoiceField)


@dataclass(frozen=True)
class Setting:
    """One value of a checkout as the next run does it."""

    name: str
    value: str
    origin: Origin = RECIPE
    recipe: str | None = None
    """The recipe's value, when the run's differs from it."""
    choice: ChoiceField | None = None
    """The choice that changes it; ``None``: no choice does."""

    @property
    def changed(self) -> bool:
        return self.recipe is not None

    def note(self) -> str:
        """Where the value comes from, and the recipe's value if it differs: ``profile mine; recipe: v0.0.1``."""
        notes = [] if self.origin.source is Source.RECIPE else [self.origin.where]
        if self.recipe is not None:
            notes.append(f"recipe: {self.recipe}")
        return "; ".join(notes)

    def describe(self) -> str:
        """``ref: main (profile mine; recipe: v0.0.1)``."""
        note = self.note()
        return f"{self.name}: {self.value}" + (f" ({note})" if note else "")


@dataclass(frozen=True)
class CheckoutView:
    """A checkout as the next run does it: its settings, the state on disk, what the next run does."""

    settings: tuple[Setting, ...]
    on_disk: str
    next_run: NextRun

    @property
    def changed(self) -> tuple[Setting, ...]:
        return tuple(s for s in self.settings if s.changed)

    def lines(self) -> list[str]:
        return [*(s.describe() for s in self.settings), f"on disk: {self.on_disk}", f"next run: {self.next_run.text}"]


def checkout_view(checkout: CheckoutState, recipe: Checkout, origins: Origins | None = None) -> CheckoutView:
    """``checkout`` as the run does it (its step with the choices applied) beside ``recipe``'s step."""
    step, origins = checkout.step, origins or {}

    def setting(name: str, value: str, recipes: str, choice: ChoiceField) -> Setting:
        origin = origins.get(choice.value, RECIPE)
        return Setting(name, value, origin, recipes if value != recipes else None, choice)

    own = str(step.local_path) if step.local_path is not None else ""
    folder = (
        setting("your own checkout", own, f"folder {recipe.folder}", ChoiceField.PATH)
        if step.local_path is not None
        else Setting(CheckoutSetting.FOLDER, str(step.folder), choice=ChoiceField.PATH)
    )
    return CheckoutView(
        settings=(
            Setting(CheckoutSetting.REPOSITORY, step.url),
            setting(CheckoutSetting.REF, step.ref, recipe.ref, ChoiceField.REF),
            setting(CheckoutSetting.DEPTH, depth_text(step.depth), depth_text(recipe.depth), ChoiceField.DEPTH),
            *(
                (Setting(CheckoutSetting.SUBMODULES, describe_submodules(step.submodules)),)
                if step.submodules is not Submodules.NONE
                else ()
            ),
            setting(CheckoutSetting.MODE, step.mode.value, recipe.mode.value, ChoiceField.MODE),
            folder,
        ),
        on_disk=describe_state(checkout),
        next_run=next_run(checkout),
    )


def depth_text(depth: int | None) -> str:
    if depth is None:
        return "the full history"
    return "the last commit" if depth == 1 else f"the last {depth} commits"


def _update(checkout: CheckoutState, state: RepoState) -> NextRun:
    step, short = checkout.step, _short(checkout.step.ref)
    if state.dirty:
        return NextRun(f"fails: {_modified(state)} (keep builds them, reset drops them)", Verdict.FAILS)
    if state.branch is not None and state.branch != short:
        return NextRun(
            f"fails: on branch {state.branch}, the recipe asks for {step.ref} (reset follows the recipe)",
            Verdict.FAILS,
        )
    if state.branch is not None:
        if state.upstream is not None and state.ahead:
            return NextRun(
                f"fails: {state.ahead} local commit(s) not on the remote (keep builds them, reset drops them)",
                Verdict.FAILS,
            )
        return NextRun(f"fetch, then fast-forward branch {short}")
    if checkout.ref_is_branch:
        return NextRun(f"fails: detached, the recipe asks for branch {short} (reset follows the recipe)", Verdict.FAILS)
    if checkout.at_ref:
        return NextRun(f"fetch {step.ref}: already at it here")
    return NextRun(f"fetch {step.ref} and move to it")


def _where(checkout: CheckoutState) -> str:
    assert checkout.state is not None
    parts = [] if checkout.at_ref else [f"not on {checkout.step.ref}"]
    if checkout.state.dirty:
        parts.append(_modified(checkout.state))
    return ", ".join(parts)


def _modified(state: RepoState) -> str:
    count = len(state.changes)
    return "no modified files" if not count else f"{count} modified file{'s' if count > 1 else ''}"


def _short(ref: str) -> str:
    return ref.removeprefix("refs/heads/").removeprefix("refs/tags/")
