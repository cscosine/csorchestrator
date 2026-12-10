"""A session: a recipe, its workspace and the profiles it can use; plans a profile and starts a run. Shared by the
command line and the view-model, so that a run starts the same way from each of them."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from csorchestrator.api.extension import BackendKind, make_backend
from csorchestrator.api.recipe import Recipe
from csorchestrator.application.checkouts import Origin, Source
from csorchestrator.backends.backend import Backend
from csorchestrator.domain.checkout import Checkout, CheckoutChoice, CheckoutMode, CheckoutSetting, choose_checkouts
from csorchestrator.domain.configuration import describe_configurations
from csorchestrator.domain.cscmake_build import name_sources
from csorchestrator.domain.plan import Plan, make_plan
from csorchestrator.domain.profile import Profile
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Step
from csorchestrator.engine.bus import EventBus, Sink
from csorchestrator.engine.executor import Executor, RunningExecution
from csorchestrator.engine.history import KEEP, RunHistory
from csorchestrator.engine.profiles import LOCAL_FILE, Available, find_profile, load_local, profiles_by_origin
from csorchestrator.engine.profiles import Origin as ProfileOrigin
from csorchestrator.engine.run_record import RunRecordSink
from csorchestrator.engine.save_profile import edit_profile, save_profile

MODE_OPTION = "--mode"
"""The command line's option of every checkout's mode in a run."""


@dataclass(frozen=True, kw_only=True)
class Session:
    recipe: Recipe
    project: Path
    """The project folder: the developer's ``cs-workspace.local.toml``."""
    workspace: Path
    available: tuple[Available, ...]
    backends: Mapping[BackendKind, Backend[Any]]
    repos: Mapping[str, CheckoutChoice]
    """The developer's choices per checkout (``[repos.<id>]`` of ``cs-workspace.local.toml``)."""

    @staticmethod
    def open(recipe: Recipe, project: Path, workspace: Path) -> Result["Session"]:
        """The profiles and choices of ``project`` (its ``cs-workspace.local.toml``) and every backend with the
        recipe's extensions (a step kind handled twice fails here); the workspace is the caller's to create."""
        local = load_local(project)
        if local.value is None:
            return Result.failure(local.diagnostics)
        available = profiles_by_origin(recipe.profiles, local.value.profiles)
        backends = {kind: make_backend(kind, recipe.extensions) for kind in BackendKind}
        problems = (*available.diagnostics, *(d for b in backends.values() for d in b.diagnostics))
        if available.value is None or any(b.value is None for b in backends.values()):
            return Result.failure(problems)
        made = {kind: b.value for kind, b in backends.items() if b.value is not None}
        return Result.success(
            Session(
                recipe=recipe,
                project=project,
                workspace=workspace,
                available=available.value,
                backends=made,
                repos=local.value.repos,
            )
        )

    def save_profile(self, profile: Profile, comment: str) -> Result["Session"]:
        """Append ``profile`` to the developer's file (a name in use is refused); the session with it available."""
        taken = {a.profile.name for a in self.available}
        saved = save_profile(self.project, profile, taken=taken, comment=comment)
        if saved.value is None:
            return Result.failure(saved.diagnostics)
        return Session.open(self.recipe, self.project, self.workspace)

    def edit_profile(self, name: str, profile: Profile | None, comment: str) -> Result["Session"]:
        """Overwrite (``profile`` named ``name``), rename (named otherwise) or delete (``None``) one of the
        developer's profiles in their file; the session with the profiles as they are then."""
        taken = {a.profile.name for a in self.available} - {name}
        edited = edit_profile(self.project, name, profile, taken=taken, comment=comment)
        if edited.value is None:
            return Result.failure(edited.diagnostics)
        return Session.open(self.recipe, self.project, self.workspace)

    def own(self, name: str) -> bool:
        """A profile of the developer's file: it can be overwritten, renamed and deleted."""
        return any(a.profile.name == name and a.origin is ProfileOrigin.LOCAL for a in self.available)

    @property
    def history(self) -> RunHistory:
        return RunHistory(self.workspace)

    def plan(
        self, profile_name: str, mode: CheckoutMode | None = None, choices: Mapping[str, CheckoutChoice] | None = None
    ) -> Result[Plan]:
        profile = find_profile(self.available, profile_name)
        if profile.value is None:
            return Result.failure(profile.diagnostics)
        return self.plan_for(profile.value, mode, choices)

    def plan_for(
        self, profile: Profile, mode: CheckoutMode | None = None, choices: Mapping[str, CheckoutChoice] | None = None
    ) -> Result[Plan]:
        """``mode``: of every checkout in this run; per checkout, over it, the profile's modes, the developer's file,
        then ``choices`` (made in a UI for this session)."""
        steps = self.steps(profile, mode, choices)
        if steps.value is None:
            return Result.failure(steps.diagnostics)
        return make_plan(steps.value, profile, self.recipe.rules)

    def steps(
        self,
        profile: Profile | None = None,
        mode: CheckoutMode | None = None,
        choices: Mapping[str, CheckoutChoice] | None = None,
        *,
        developer: bool = True,
    ) -> Result[tuple[Step, ...]]:
        """The recipe's steps as this run does them: the run-wide ``mode``, then per checkout the profile's mode, the
        developer's file (``developer``: not for a generated workflow, the recipe's own), the session's
        ``choices``."""
        layers = [
            dict(profile.checkouts if profile else ()),
            dict(self.repos) if developer else {},
            dict(choices or {}),
        ]
        merged: dict[str, CheckoutChoice] = {}
        for layer in layers:
            for step_id, choice in layer.items():
                merged[step_id] = choice.over(merged.get(step_id, CheckoutChoice()))
        chosen = choose_checkouts(self.recipe.steps, run_mode=mode, choices=merged)
        if chosen.value is None:
            return chosen
        return Result.success(name_sources(chosen.value, self.project.name), chosen.diagnostics)

    def origins(
        self,
        profile: Profile | None = None,
        mode: CheckoutMode | None = None,
        choices: Mapping[str, CheckoutChoice] | None = None,
    ) -> dict[str, dict[str, Origin]]:
        """Per checkout id, where each value ``steps`` gives it comes from (``ref``, ``depth``, ``mode``, ``path``);
        a value absent: the recipe's. The layers of ``steps``, in its order."""
        layers = (
            [] if profile is None else [(Origin(Source.PROFILE, f"profile {profile.name}"), dict(profile.checkouts))]
        )
        layers += [
            (Origin(Source.LOCAL_FILE, LOCAL_FILE), dict(self.repos)),
            (Origin(Source.HERE, "chosen here"), dict(choices or {})),
        ]
        found: dict[str, dict[str, Origin]] = {}
        for origin, layer in layers:
            for step_id, choice in layer.items():
                values = {
                    CheckoutSetting.REF: choice.ref,
                    CheckoutSetting.DEPTH: choice.depth,
                    CheckoutSetting.MODE: choice.mode,
                    CheckoutSetting.PATH: choice.local_path,
                }
                mine = found.setdefault(step_id, {})
                if choice.recipe_folder:
                    mine.pop(CheckoutSetting.PATH, None)
                mine.update({k: origin for k, v in values.items() if v is not None})
        for step in self.recipe.steps:
            if not isinstance(step, Checkout):
                continue
            mine = found.setdefault(step.id, {})
            if CheckoutSetting.MODE not in mine and CheckoutSetting.PATH in mine:  # one's own: keep, from that choice
                mine[CheckoutSetting.MODE] = mine[CheckoutSetting.PATH]
            elif CheckoutSetting.MODE not in mine and mode is not None:
                mine[CheckoutSetting.MODE] = Origin(Source.COMMAND_LINE, MODE_OPTION)
        return found

    def start(
        self,
        plan: Plan,
        sinks: Sequence[Sink],
        backend: BackendKind = BackendKind.LOCAL,
        origins: Mapping[str, Mapping[str, Origin]] | None = None,
    ) -> RunningExecution[Any]:
        """Prune the history, then run ``plan`` on ``backend`` on a worker thread: ``sinks`` and the run record see
        its events; ``origins`` (``origins()``): where each checkout value comes from, in the record."""
        self.history.prune(keep=KEEP - 1)  # with this run: KEEP
        bus = EventBus()
        named = {i: {k: o.where for k, o in values.items()} for i, values in (origins or {}).items()}
        bus.subscribe(
            RunRecordSink(self.workspace, named)
        )  # first: at the end of the run, the others can read its record
        for sink in sinks:
            bus.subscribe(sink)
        return Executor(
            plan=plan, backend=self.backends[backend], bus=bus, workspace=self.workspace, project=self.project
        ).start()


def destructive_actions(plan: Plan) -> tuple[str, ...]:
    """The destructive actions a plan runs, each as ``step (action)``, with its configurations and the places it
    deletes when the step says them (``build/fmt [v] (delete-build on debug; deletes build/v/fmt/debug)``): what
    the user confirms first."""
    found: list[str] = []
    for entry in plan.selected:
        for run in entry.runs:
            if not run.action.destructive:
                continue
            what = run.action.name
            if run.configurations:
                what += f" on {describe_configurations(run.configurations)}"
            deleted = entry.step.deleted_by(run.action, run.configurations)
            if deleted:
                what += "; deletes " + ", ".join(str(c.resource.path) for c in deleted)
            found.append(f"{entry.step.key.describe()} ({what})")
    return tuple(found)
