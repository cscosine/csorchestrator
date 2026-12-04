"""A session: a recipe, its workspace and the profiles it can use; plans a profile and starts a run. Shared by the
command line and the view-model, so that a run starts the same way from each of them."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from csorchestrator.api.extension import BackendKind, make_backend
from csorchestrator.api.recipe import Recipe
from csorchestrator.backends.backend import Backend
from csorchestrator.domain.plan import Plan, make_plan
from csorchestrator.domain.profile import Profile
from csorchestrator.domain.result import Result
from csorchestrator.engine.bus import EventBus, Sink
from csorchestrator.engine.executor import Executor, RunningExecution
from csorchestrator.engine.history import KEEP, RunHistory
from csorchestrator.engine.profiles import Available, available_profiles, find_profile
from csorchestrator.engine.run_record import RunRecordSink


@dataclass(frozen=True, kw_only=True)
class Session:
    recipe: Recipe
    workspace: Path
    available: tuple[Available, ...]
    backends: Mapping[BackendKind, Backend[Any]]

    @staticmethod
    def open(recipe: Recipe, project: Path, workspace: Path) -> Result["Session"]:
        """The profiles of ``project`` (its ``cs-workspace.local.toml``) and every backend with the recipe's
        extensions (a step kind handled twice fails here); the workspace is the caller's to create."""
        available = available_profiles(recipe.profiles, project)
        backends = {kind: make_backend(kind, recipe.extensions) for kind in BackendKind}
        problems = (*available.diagnostics, *(d for b in backends.values() for d in b.diagnostics))
        if available.value is None or any(b.value is None for b in backends.values()):
            return Result.failure(problems)
        made = {kind: b.value for kind, b in backends.items() if b.value is not None}
        return Result.success(Session(recipe=recipe, workspace=workspace, available=available.value, backends=made))

    @property
    def history(self) -> RunHistory:
        return RunHistory(self.workspace)

    def plan(self, profile_name: str) -> Result[Plan]:
        profile = find_profile(self.available, profile_name)
        if profile.value is None:
            return Result.failure(profile.diagnostics)
        return self.plan_for(profile.value)

    def plan_for(self, profile: Profile) -> Result[Plan]:
        return make_plan(self.recipe.steps, profile, self.recipe.rules)

    def start(
        self, plan: Plan, sinks: Sequence[Sink], backend: BackendKind = BackendKind.LOCAL
    ) -> RunningExecution[Any]:
        """Prune the history, then run ``plan`` on ``backend`` on a worker thread: ``sinks`` and the run record see
        its events."""
        self.history.prune(keep=KEEP - 1)  # with this run: KEEP
        bus = EventBus()
        bus.subscribe(RunRecordSink(self.workspace))  # first: at the end of the run, the others can read its record
        for sink in sinks:
            bus.subscribe(sink)
        return Executor(plan=plan, backend=self.backends[backend], bus=bus, workspace=self.workspace).start()


def destructive_actions(plan: Plan) -> tuple[str, ...]:
    """The destructive actions a plan runs, each as ``step (action)``: what the user confirms first."""
    return tuple(f"{e.step.key.describe()} ({a.name})" for e in plan.selected for a in e.actions if a.destructive)
