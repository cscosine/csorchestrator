"""A session: a recipe, its workspace and the profiles it can use; plans a profile and starts a run. Shared by the
command line and the view-model, so that a run starts the same way from each of them."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from csorchestrator.api.extension import BackendKind, make_backend
from csorchestrator.api.recipe import Recipe
from csorchestrator.application.checkouts import Origin, Source
from csorchestrator.backends.backend import Backend
from csorchestrator.domain.checkout import Checkout, CheckoutChoice, CheckoutMode, CheckoutSetting, choose_checkouts
from csorchestrator.domain.configuration import describe_configurations
from csorchestrator.domain.cscmake_build import name_sources
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.host import HostPlatform, HostVerdict, OffByDefault, Unrunnable, runnable_here
from csorchestrator.domain.packaging import ReleaseStep
from csorchestrator.domain.plan import Plan, SkipReason, make_plan
from csorchestrator.domain.platform import Compiler
from csorchestrator.domain.profile import Profile
from csorchestrator.domain.provide_step import choose_providers
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import Variant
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


class SessionCode(StrEnum):
    VARIANT_UNKNOWN = "variant-unknown"
    VARIANT_NOT_HERE = "variant-not-here"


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
    providers: Mapping[str, Path] = field(default_factory=dict)
    """The developer's release folder per provider (``[providers.<name>] folder``)."""
    host: HostPlatform | None = None
    """This host's platform (``toolbox.host_probe``): a run leaves out the variants it cannot run; ``None``: every
    variant runs (a generated workflow, the tests)."""

    @staticmethod
    def open(recipe: Recipe, project: Path, workspace: Path, host: HostPlatform | None = None) -> Result["Session"]:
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
                providers=local.value.providers,
                host=host,
            )
        )

    def save_profile(self, profile: Profile, comment: str) -> Result["Session"]:
        """Append ``profile`` to the developer's file (a name in use is refused); the session with it available."""
        taken = {a.profile.name for a in self.available}
        saved = save_profile(self.project, profile, taken=taken, comment=comment)
        if saved.value is None:
            return Result.failure(saved.diagnostics)
        return Session.open(self.recipe, self.project, self.workspace, self.host)

    def edit_profile(self, name: str, profile: Profile | None, comment: str) -> Result["Session"]:
        """Overwrite (``profile`` named ``name``), rename (named otherwise) or delete (``None``) one of the
        developer's profiles in their file; the session with the profiles as they are then."""
        taken = {a.profile.name for a in self.available} - {name}
        edited = edit_profile(self.project, name, profile, taken=taken, comment=comment)
        if edited.value is None:
            return Result.failure(edited.diagnostics)
        return Session.open(self.recipe, self.project, self.workspace, self.host)

    def own(self, name: str) -> bool:
        """A profile of the developer's file: it can be overwritten, renamed and deleted."""
        return any(a.profile.name == name and a.origin is ProfileOrigin.LOCAL for a in self.available)

    @property
    def version(self) -> str | None:
        """The version the recipe releases; ``None``: it releases nothing."""
        return next((s.version for s in self.recipe.steps if isinstance(s, ReleaseStep)), None)

    @property
    def history(self) -> RunHistory:
        return RunHistory(self.workspace)

    @property
    def variants(self) -> tuple[Variant, ...]:
        """The recipe's variants, in the order of its steps."""
        return tuple(dict.fromkeys(v for s in self.recipe.steps for v in sorted(s.scope.variants(), key=_name)))

    def verdicts(self) -> dict[Variant, HostVerdict]:
        """Each variant of the recipe: ``None`` when it runs on this host by default, ``OffByDefault`` when it runs
        only chosen, else why it does not (no host: every one runs)."""
        if self.host is None:
            return dict.fromkeys(self.variants)
        return runnable_here(self.variants, self.host)

    def variants_off(self, chosen: Collection[Variant] | None = None) -> dict[Variant, SkipReason]:
        """The variants a run leaves out, and why: not on this host, else not in ``chosen`` (``None``: every one that
        runs here by default)."""
        off: dict[Variant, SkipReason] = {}
        for variant, reason in self.verdicts().items():
            if isinstance(reason, Unrunnable):
                off[variant] = SkipReason.NOT_HERE
            elif chosen is None and isinstance(reason, OffByDefault):
                off[variant] = SkipReason.OFF_BY_DEFAULT
            elif chosen is not None and variant not in chosen:
                off[variant] = SkipReason.NOT_CHOSEN
        return off

    def choose_variants(self, words: Sequence[str]) -> Result[frozenset[Variant]]:
        """The variants named by ``words``, each a variant's name (one off by default too) or a compiler (its variants
        that run here by default). A word that names nothing, a variant that does not run here or a compiler with none
        that runs: an error."""
        verdicts = self.verdicts()
        by_name = {v.name: v for v in verdicts}
        compilers = {c.value: c for c in Compiler}
        chosen: set[Variant] = set()
        errors: list[Diagnostic] = []
        not_here = SessionCode.VARIANT_NOT_HERE
        for word in words:
            if word in by_name:
                reason = verdicts[by_name[word]]
                if isinstance(reason, Unrunnable):
                    errors.append(Diagnostic.error(not_here, f"variant {word} does not run here: {reason.describe()}"))
                chosen.add(by_name[word])
            elif word in compilers:
                runs = {v for v, reason in verdicts.items() if reason is None and _compiler(v) is compilers[word]}
                if not runs:
                    errors.append(Diagnostic.error(not_here, f"no variant of compiler {word} runs on this host"))
                chosen |= runs
            else:
                hint = "the variants: describe; the compilers: " + ", ".join(compilers)
                errors.append(
                    Diagnostic.error(SessionCode.VARIANT_UNKNOWN, f"no variant or compiler {word}", hint=hint)
                )
        return Result.failure(errors) if errors else Result.success(frozenset(chosen))

    def plan(
        self,
        profile_name: str,
        mode: CheckoutMode | None = None,
        choices: Mapping[str, CheckoutChoice] | None = None,
        variants: Collection[Variant] | None = None,
    ) -> Result[Plan]:
        profile = find_profile(self.available, profile_name)
        if profile.value is None:
            return Result.failure(profile.diagnostics)
        return self.plan_for(profile.value, mode, choices, variants)

    def plan_for(
        self,
        profile: Profile,
        mode: CheckoutMode | None = None,
        choices: Mapping[str, CheckoutChoice] | None = None,
        variants: Collection[Variant] | None = None,
    ) -> Result[Plan]:
        """``mode``: of every checkout in this run; per checkout, over it, the profile's modes, the developer's file,
        then ``choices`` (made in a UI for this session). ``variants``: the ones this run builds (``None``: every one
        that runs here); the others, and those this host cannot run, are left out (``variants_off``)."""
        steps = self.steps(profile, mode, choices)
        if steps.value is None:
            return Result.failure(steps.diagnostics)
        return make_plan(steps.value, profile, self.recipe.rules, off=self.variants_off(variants))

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
        ``choices``. The project's own source has the name of its folder; on a runner the repository's, the recipe's,
        whatever the folder the workflow is generated in."""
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
        provided = choose_providers(chosen.value, self.providers if developer else {})
        return Result.success(
            name_sources(provided, self.project.name if developer else self.recipe.name), chosen.diagnostics
        )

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
            RunRecordSink(self.workspace, named, project=self.recipe.name, version=self.version)
        )  # first: at the end of the run, the others can read its record
        for sink in sinks:
            bus.subscribe(sink)
        return Executor(
            plan=plan, backend=self.backends[backend], bus=bus, workspace=self.workspace, project=self.project
        ).start()


def _name(variant: Variant) -> str:
    return variant.name


def _compiler(variant: Variant) -> Compiler | None:
    return variant.platform.compiler if variant.platform is not None else None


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
