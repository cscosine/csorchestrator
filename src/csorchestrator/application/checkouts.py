"""The state of every checkout, from the local state only (no network): ``csorchestrator status``, and the UIs."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.step import Step
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.git import Git, GitFailed, RepoState
from csorchestrator.foundation.process import Stopped


@dataclass(frozen=True, kw_only=True)
class CheckoutState:
    step: Checkout
    path: Path
    state: RepoState | None = None
    """``None``: not checked out, or ``problem``."""
    problem: str | None = None


def checkout_states(steps: Sequence[Step], workspace: Path) -> list[CheckoutState]:
    git = Git(CancellationToken())
    states = []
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
        else:
            states.append(CheckoutState(step=step, path=path, state=state))
    return states


def describe_state(checkout: CheckoutState) -> str:
    """``branch main @ 1a2b3c4d5e6f, 2 ahead, 1 behind, 3 modified``; or why there is no state."""
    if checkout.problem is not None:
        return checkout.problem
    state = checkout.state
    if state is None:
        return "not checked out"
    on = f"branch {state.branch}" if state.branch is not None else "detached"
    parts = [f"{on} @ {state.commit[:12] if state.commit else 'no commit'}"]
    if state.upstream is not None and (state.ahead or state.behind):
        parts.append(f"{state.ahead} ahead, {state.behind} behind")
    if state.changes:
        parts.append(f"{len(state.changes)} modified")
    return ", ".join(parts)
