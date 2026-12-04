"""The checkouts as they are on disk and what the next run does with them, from the local state only (no network):
``csorchestrator status`` and ``describe``, and the UIs' step details."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from csorchestrator.domain.checkout import Checkout, CheckoutChoice, CheckoutMode
from csorchestrator.domain.step import Step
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


def next_run(checkout: CheckoutState) -> str:
    """What the next run does with the checkout, by its mode and what is on disk; a failure when it is certain."""
    step, state = checkout.step, checkout.state
    if step.local_path is not None:
        return "used as it is (your own checkout)" if state is not None else "fails: not a git checkout"
    if checkout.problem is not None:
        return f"git cannot read it: {checkout.problem}"
    if state is None:
        return f"clone {step.ref}, {depth_text(step.depth)}"
    match step.mode:
        case CheckoutMode.KEEP:
            if checkout.at_ref and not state.dirty:
                return "kept as it is, no network"
            return f"kept as it is, no network; a warning: {_where(checkout)}"
        case CheckoutMode.RESET:
            drops = f"; drops {_modified(state)}" if state.dirty else ""
            return f"reset to {step.ref}, fetching only what is missing{drops}"
        case CheckoutMode.UPDATE:
            return _update(checkout, state)


def preview_lines(checkout: CheckoutState, recipe: Checkout, *, chosen: CheckoutChoice | None = None) -> list[str]:
    """A checkout as the next run does it: each value (with the recipe's, when a choice changed it; ``chosen``: made
    in the UI), the state on disk, what the next run does."""
    step = checkout.step
    here = chosen or CheckoutChoice()

    def recipe_said(value: object, recipes: object) -> str:
        return f" (recipe: {recipes})" if value != recipes else ""

    mode = " (chosen here)" if here.mode is not None else recipe_said(step.mode.value, recipe.mode.value)
    depth = (
        " (chosen here)" if here.depth is not None else recipe_said(depth_text(step.depth), depth_text(recipe.depth))
    )
    folder = f"your own checkout: {step.local_path}" if step.local_path is not None else f"folder: {step.folder}"
    return [
        f"repository: {step.url}",
        f"ref: {step.ref}{recipe_said(step.ref, recipe.ref)}",
        f"depth: {depth_text(step.depth)}{depth}",
        f"mode: {step.mode.value}{mode}",
        folder,
        f"on disk: {describe_state(checkout)}",
        f"next run: {next_run(checkout)}",
    ]


def depth_text(depth: int | None) -> str:
    if depth is None:
        return "the full history"
    return "the last commit" if depth == 1 else f"the last {depth} commits"


def _update(checkout: CheckoutState, state: RepoState) -> str:
    step, short = checkout.step, _short(checkout.step.ref)
    if state.dirty:
        return f"fails: {_modified(state)} (keep builds them, reset drops them)"
    if state.branch is not None and state.branch != short:
        return f"fails: on branch {state.branch}, the recipe asks for {step.ref} (reset follows the recipe)"
    if state.branch is not None:
        if state.upstream is not None and state.ahead:
            return f"fails: {state.ahead} local commit(s) not on the remote (keep builds them, reset drops them)"
        return f"fetch, then fast-forward branch {short}"
    if checkout.ref_is_branch:
        return f"fails: detached, the recipe asks for branch {short} (reset follows the recipe)"
    if checkout.at_ref:
        return f"fetch {step.ref}: already at it here"
    return f"fetch {step.ref} and move to it"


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
