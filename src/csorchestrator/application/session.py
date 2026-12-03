"""A session: a recipe, its workspace and the profiles it can use; plans a profile and starts a run. Shared by the
command line and the view-model, so that a run starts the same way from each of them."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from csorchestrator.api.recipe import Recipe
from csorchestrator.backends.local import LocalContext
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

    @staticmethod
    def open(recipe: Recipe, project: Path, workspace: Path) -> Result["Session"]:
        """The profiles of ``project`` (its ``cs-workspace.local.toml``); the workspace is the caller's to create."""
        available = available_profiles(recipe.profiles, project)
        if available.value is None:
            return Result.failure(available.diagnostics)
        return Result.success(Session(recipe=recipe, workspace=workspace, available=available.value))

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

    def start(self, plan: Plan, sinks: Sequence[Sink]) -> RunningExecution[LocalContext]:
        """Prune the history, then run ``plan`` on a worker thread: ``sinks`` and the run record see its events."""
        self.history.prune(keep=KEEP - 1)  # with this run: KEEP
        bus = EventBus()
        bus.subscribe(RunRecordSink(self.workspace))  # first: at the end of the run, the others can read its record
        for sink in sinks:
            bus.subscribe(sink)
        return Executor(plan=plan, backend=self.recipe.backend, bus=bus, workspace=self.workspace).start()


def destructive_actions(plan: Plan) -> tuple[str, ...]:
    """The destructive actions a plan runs, each as ``step (action)``: what the user confirms first."""
    return tuple(f"{e.step.key.describe()} ({a.name})" for e in plan.selected for a in e.actions if a.destructive)
