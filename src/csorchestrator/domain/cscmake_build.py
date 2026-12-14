"""The csCMake build step (S2c): one csCMake project built in one variant, on the configurations a profile keeps.

csCMake's, not any CMake project's: its folders, presets and source places are csCMake's layouts. A build by the
recipe's own commands (Qt's configure script) is ``domain.command_build``; both are a ``SourcedBuild``.

Its folders are csCMake's (its layouts, plan B14), relative to the workspace::

    build/<variant>/<name>/<configuration>   a single-config generator (Ninja): one per configuration
    build/<variant>/<name>                   a multi-config generator: one for every configuration
    install/<variant>/<name>                 shared by every configuration
    deploy/<variant>/<name>                  shared by every configuration

``<name>`` is the source folder's name (CMake's ``${sourceDirName}``). With csCMake's ``-short`` layouts ``<variant>``
is its short name under ``build/`` only (``short_variant``: clear of the path length limit of Windows). The source is
one of two kinds, each with the csCMake layout that finds the workspace from it:

- a checkout (``FromCheckout``), in ``<workspace>/src/<name>``: layout ``src`` (the libraries, the forks);
- the project itself (``THE_PROJECT``), the folder of the project script: layout ``standalone``, the workspace
  ``<project>/_csw`` (the applications).

The presets of each configuration are named by the recipe (``toolbox.cscmake`` names csCMake's). The step's actions
run in the order it declares them, whatever the order a profile names them in. Its ``run`` runs its configurations in
the build's ``BuildOrder``: phase by phase (every configuration built before any is tested) or one configuration after
the other.
"""

import dataclasses
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import PurePosixPath

from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.claims import Claim, Folder
from csorchestrator.domain.configuration import Configuration, describe_configurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.platform import Platform
from csorchestrator.domain.scope import COMMON, PerVariant, Variant
from csorchestrator.domain.step import DEFAULT_ACTION, DELETE, Action, ActionRun, Deploys, Installed, Step
from csorchestrator.domain.workspace import Area

PROJECT_SETUP = "csCMakeProjectSetup.json"
"""The file of a csCMake project that includes its layout."""


class Layout(Enum):
    """The csCMake layouts a build supports, one per kind of source (where a project finds its workspace and csCMake)
    and names of the build folders. csCMake has others (``env``): a project including one of them is not built."""

    SRC = "src"
    SRC_SHORT = "src-short"
    STANDALONE = "standalone"
    STANDALONE_SHORT = "standalone-short"


SHORT_LAYOUTS = {Layout.SRC: Layout.SRC_SHORT, Layout.STANDALONE: Layout.STANDALONE_SHORT}
"""A layout: the same with the short names of the build folders."""


@dataclass(frozen=True)
class FromCheckout:
    """The folder of a checkout step of the recipe, by its id (also a need of the build)."""

    step_id: str

    @property
    def layout(self) -> Layout:
        return Layout.SRC

    def describe(self) -> str:
        return f"checkout {self.step_id!r}"


@dataclass(frozen=True)
class TheProject:
    """The project folder itself: the folder of the project script."""

    @property
    def layout(self) -> Layout:
        return Layout.STANDALONE

    def describe(self) -> str:
        return "the project"


THE_PROJECT = TheProject()

BuildSource = FromCheckout | TheProject


@dataclass(frozen=True, kw_only=True)
class ConfigurationPresets:
    """The CMake presets of one configuration (a multi-config generator: one configure preset for all)."""

    configuration: Configuration
    configure: str
    build: str
    install: str
    test: str


LAYOUT_FOLDER = ("presets", "layout")
"""Where csCMake keeps its layouts: an include of ``<csCMake>/presets/layout/<layout>.json`` names the layout."""


class BuildSetting(StrEnum):
    """The values of a build, by name: in its settings (the run record) and in the views."""

    SOURCE = "source"
    VARIANT = "variant"
    CONFIGURATIONS = "configurations"
    ORDER = "order"
    CONFIGURE = "configure"
    BUILD = "build"
    INSTALL = "install"


CACHE = "CMakeCache.txt"
"""In a configured build folder."""


class Tool(Enum):
    CMAKE = "cmake"
    CTEST = "ctest"


_PRESET = "--preset"


class BuildOrder(Enum):
    """The order of the commands of a build's ``run`` on several configurations, after the configures."""

    BY_PHASE = "by-phase"
    """Every configuration built, then every one installed, then tested: every compile error before the time of the
    tests (a long build)."""
    BY_CONFIGURATION = "by-configuration"
    """One configuration built, installed and tested, then the next."""


BUILD_PREFIX = "build/"
"""Of a build step's id in the project API: ``build/<repository>``."""


class Phase(Enum):
    """What a command does, for its name (a workflow step's)."""

    PREPARE = "prepare"
    CONFIGURE = "configure"
    BUILD = "build"
    INSTALL = "install"
    TEST = "test"
    CLEAN = "clean"


@dataclass(frozen=True)
class Command:
    """One command of a build action, run in the source folder. ``configuration``: the one it is for; ``None``: a
    multi-config generator's configure, of every configuration."""

    tool: Tool
    args: tuple[str, ...]
    phase: Phase
    configuration: Configuration | None = None

    @property
    def words(self) -> tuple[str, ...]:
        return (self.tool.value, *self.args)

    @property
    def title(self) -> str:
        """``build debug``, ``configure`` (every configuration)."""
        return self.phase.value + (f" {self.configuration.name}" if self.configuration is not None else "")


def _configure(step: "CsCMakeBuild", presets: ConfigurationPresets, *, fresh: bool = False) -> Command:
    configuration = None if step.multi_config else presets.configuration
    return Command(
        Tool.CMAKE, (_PRESET, presets.configure, *(("--fresh",) if fresh else ())), Phase.CONFIGURE, configuration
    )


def _build(phase: Phase, presets: ConfigurationPresets, preset: str, *more: str) -> Command:
    return Command(Tool.CMAKE, ("--build", _PRESET, preset, *more), phase, presets.configuration)


def _test(presets: ConfigurationPresets) -> Command:
    return Command(Tool.CTEST, (_PRESET, presets.test), Phase.TEST, presets.configuration)


class CsCMakeCode(StrEnum):
    VARIANT = "cscmake.variant"
    PRESETS = "cscmake.presets"
    SOURCE_UNKNOWN = "cscmake.source.unknown"
    SOURCE_NOT_A_CHECKOUT = "cscmake.source.not-a-checkout"
    SOURCE_OWN_PATH = "cscmake.source.own-path"
    SOURCE_FOLDER = "cscmake.source.folder"
    SOURCE_UNNAMED = "cscmake.source.unnamed"
    DELETE_SHARED = "cscmake.delete.shared"


RUN = Action(name=DEFAULT_ACTION.name, description="configure, build, install, then test (in the build's order)")
CONFIGURE = Action(name="configure", description="configure the build folder (cmake --preset)")
FRESH = Action(name="fresh", description="configure from an empty cache (cmake --preset --fresh; the objects kept)")
BUILD = Action(name="build", description="build (configured first only when the build folder has no cache)")
INSTALL = Action(name="install", description="build and install, in the install folder shared by the configurations")
TEST = Action(name="test", description="run the tests as built (ctest; never builds first)")
CLEAN = Action(name="clean", description="remove what the build made, the cache kept (--target clean)")
DELETE_BUILD = Action(
    name="delete-build",
    description="delete the build folder (a multi-config generator: the one of every configuration)",
    effects=frozenset({Effect.DESTRUCTIVE}),
)
DELETE_INSTALL = Action(
    name="delete-install",
    description="delete the install and deploy folders, shared by every configuration",
    effects=frozenset({Effect.DESTRUCTIVE}),
)


@dataclass(frozen=True, kw_only=True)
class SourcedBuild(Step):
    """What every kind of build has: its ``source``, in one variant (the scope), and the folders named after both.
    ``source_name``: the source folder's name (``${sourceDirName}``), named before the plan by ``name_sources``.
    ``short_variant``: the variant's name in the build folder; ``None``: its id."""

    source: BuildSource
    source_name: str | None = None
    short_variant: str | None = None
    group: str | None = Area.BUILD.value

    def __post_init__(self) -> None:
        if isinstance(self.source, FromCheckout) and self.source.step_id not in self.needs:
            object.__setattr__(self, "needs", (self.source.step_id, *self.needs))

    @property
    def variant(self) -> Variant | None:
        return self.scope.variant if isinstance(self.scope, PerVariant) else None

    @property
    def platform(self) -> Platform | None:
        return self.variant.platform if self.variant is not None else None

    def _folder(self, area: Area, variant: str | None = None) -> PurePosixPath | None:
        if self.variant is None or self.source_name is None:
            return None
        return area.folder / (variant or self.variant.name) / self.source_name

    @property
    def install_folder(self) -> PurePosixPath | None:
        return self._folder(Area.INSTALL)

    @property
    def deploy_folder(self) -> PurePosixPath | None:
        return self._folder(Area.DEPLOY)

    def validate_against(self, steps: Sequence[Step]) -> tuple[Diagnostic, ...]:
        """A checkout source: a checkout of the recipe (common or in the build's variant), in the workspace's
        ``src/<name>``; never one's own folder elsewhere (csCMake finds the workspace from the source's place). Every
        source named (``name_sources``)."""
        problems: list[Diagnostic] = []
        if isinstance(self.source, FromCheckout):
            problems += self._checkout_problems(steps, self.source)
        if self.source_name is None:
            problems.append(
                Diagnostic.error(
                    CsCMakeCode.SOURCE_UNNAMED,
                    f"the folder name of {self.source.describe()} is not known",
                    step=self.key,
                    hint="a bug: the steps are named by domain.cscmake_build.name_sources before the plan",
                )
            )
        return tuple(problems)

    def _checkout_problems(self, steps: Sequence[Step], source: FromCheckout) -> list[Diagnostic]:
        found = source_step(steps, source, self)
        if found is None:
            return [
                Diagnostic.error(
                    CsCMakeCode.SOURCE_UNKNOWN,
                    f"{source.describe()} is not a step of the recipe in the build's variant or a common one",
                    step=self.key,
                )
            ]
        if not isinstance(found, Checkout):
            return [
                Diagnostic.error(
                    CsCMakeCode.SOURCE_NOT_A_CHECKOUT,
                    f"{source.describe()} is a {type(found).__name__} step, not a checkout",
                    step=self.key,
                )
            ]
        if found.local_path is not None:
            return [
                Diagnostic.error(
                    CsCMakeCode.SOURCE_OWN_PATH,
                    f"{source.describe()} is built: it cannot be a folder of one's own ({found.local_path})",
                    step=self.key,
                    hint=(
                        f"csCMake finds the workspace from the source's place: work in its checkout in the workspace,"
                        f" {found.folder}, with mode keep"
                    ),
                )
            ]
        if found.folder.parent != Area.SRC.folder:
            return [
                Diagnostic.error(
                    CsCMakeCode.SOURCE_FOLDER,
                    f"{source.describe()} is in {found.folder}: a built checkout is in {Area.SRC.folder}/<name>",
                    step=self.key,
                    hint=f"csCMake's {source.layout.value} layout finds the workspace two folders above the source",
                )
            ]
        return []

    def built_from(self) -> str | None:
        return self.source.step_id if isinstance(self.source, FromCheckout) else None


@dataclass(frozen=True, kw_only=True)
class CsCMakeBuild(SourcedBuild):
    """``source``: what is built. ``presets``: per configuration, in the order they run. ``order``: the order of the
    ``run`` commands on several configurations. ``source_name``: the source folder's name (``${sourceDirName}``),
    named before the plan by ``name_sources``. ``short_variant``: the variant's name in the build folder, for a
    project on a ``-short`` layout; ``None``: its id. The scope is the variant (``PerVariant``, a build variant: its
    ``platform``)."""

    presets: tuple[ConfigurationPresets, ...]
    order: BuildOrder = BuildOrder.BY_PHASE
    default: Action = RUN
    extras: tuple[Action, ...] = (CONFIGURE, FRESH, CLEAN, BUILD, INSTALL, TEST, DELETE_BUILD, DELETE_INSTALL, DELETE)

    actions_in_order = True

    @property
    def multi_config(self) -> bool:
        return self.platform is not None and self.platform.generator.multi_config

    @property
    def layout(self) -> Layout:
        """The csCMake layout the source includes: its folders are this step's."""
        return self.source.layout if self.short_variant is None else SHORT_LAYOUTS[self.source.layout]

    def configurations(self) -> tuple[Configuration, ...]:
        return tuple(p.configuration for p in self.presets)

    def presets_of(self, configuration: Configuration) -> ConfigurationPresets:
        return next(p for p in self.presets if p.configuration == configuration)

    # --- folders (csCMake's), relative to the workspace; ``None`` while the source is not named ---

    def build_folder(self, configuration: Configuration) -> PurePosixPath | None:
        folder = self._folder(Area.BUILD, self.short_variant)
        if folder is None or self.multi_config:
            return folder
        return folder / configuration.name

    def build_folders(self, configurations: Sequence[Configuration]) -> tuple[PurePosixPath, ...]:
        """The build folders of ``configurations``, each once."""
        found = (self.build_folder(c) for c in configurations)
        return tuple(dict.fromkeys(f for f in found if f is not None))

    # --- rules ---

    def validate(self) -> tuple[Diagnostic, ...]:
        problems: list[Diagnostic] = []
        if self.platform is None:
            problems.append(
                Diagnostic.error(
                    CsCMakeCode.VARIANT,
                    f"{self.key.describe()!r} is not in a build variant",
                    step=self.key,
                    hint="its scope: PerVariant of a variant with a platform (toolbox.cscmake.variant)",
                )
            )
        if not self.presets:
            problems.append(Diagnostic.error(CsCMakeCode.PRESETS, "no configuration to build", step=self.key))
        for presets in self.presets:
            names = (presets.configure, presets.build, presets.install, presets.test)
            if not all(n.strip() for n in names):
                problems.append(
                    Diagnostic.error(
                        CsCMakeCode.PRESETS,
                        f"configuration {presets.configuration.name!r}: a preset without a name",
                        step=self.key,
                    )
                )
        return tuple(problems)

    def installed(self) -> Installed | None:
        folder = self.install_folder
        return None if folder is None else Installed(folder, self.configurations())

    def deploys(self) -> Deploys | None:
        folder = self._folder(Area.BUILD, self.short_variant)
        return None if folder is None else Deploys(folder, self.configurations())

    def claims(self) -> tuple[Claim, ...]:
        """Its build folders (each configuration's, or one for all), its install and deploy folders: the same build
        twice is the same work, done once."""
        install, deploy = self.install_folder, self.deploy_folder
        if install is None or deploy is None or self.variant is None:
            return ()  # not named or not in a variant: validate says so
        what = f"cmake {self.source.describe()} ({self.source_name}) in {self.variant.name}"
        built = [
            Claim(Folder(folder), f"{what}, preset {self.presets_of(c).configure}")
            for c in self.configurations()
            if (folder := self.build_folder(c)) is not None
        ]
        unique = tuple(dict.fromkeys(built))
        return (*unique, Claim(Folder(install), f"{what}, installed"), Claim(Folder(deploy), f"{what}, deployed"))

    def deleted_by(self, action: Action, configurations: tuple[Configuration, ...]) -> tuple[Claim, ...] | None:
        """``delete-build``: the build folders of ``configurations``; ``delete-install``: the install and deploy
        folders; ``delete``: everything."""
        claims = self.claims()
        if action == DELETE_BUILD:
            folders = set(self.build_folders(configurations))
            return tuple(c for c in claims if c.resource.path in folders)
        if action == DELETE_INSTALL:
            kept = {self.install_folder, self.deploy_folder}
            return tuple(c for c in claims if c.resource.path in kept)
        return super().deleted_by(action, configurations)

    def validate_run(self, run: ActionRun) -> tuple[Diagnostic, ...]:
        """``delete-build`` on some of the configurations of a multi-config generator is refused: their build folder
        is one (it would delete the others too)."""
        if run.action != DELETE_BUILD or not self.multi_config:
            return ()
        every = self.configurations()
        if set(run.configurations) >= set(every):
            return ()
        return (
            Diagnostic.error(
                CsCMakeCode.DELETE_SHARED,
                f"{self.label}: {DELETE_BUILD.name} on {describe_configurations(run.configurations)} only: its build"
                f" folder is shared by {describe_configurations(every)} (multi-config generator), deleting it deletes"
                " all of them",
                step=self.key,
                hint=f"every configuration to delete the folder; {CLEAN.name} removes what one configuration built",
            ),
        )

    def settings(self) -> tuple[tuple[str, str], ...]:
        """By ``BuildSetting``: the source, the variant, the configurations and their order, their configure presets,
        the build and install folders."""
        configurations = self.configurations()
        presets = dict.fromkeys(self.presets_of(c).configure for c in configurations)
        return (
            (BuildSetting.SOURCE, f"{self.source.describe()} ({self.source_name})"),
            (BuildSetting.VARIANT, self.variant.name if self.variant is not None else ""),
            (BuildSetting.CONFIGURATIONS, describe_configurations(configurations)),
            (BuildSetting.ORDER, self.order.value),
            (BuildSetting.CONFIGURE, ", ".join(presets)),
            (BuildSetting.BUILD, ", ".join(str(f) for f in self.build_folders(configurations))),
            (BuildSetting.INSTALL, str(self.install_folder)),
        )


def commands(
    step: CsCMakeBuild,
    action: Action,
    configurations: Sequence[Configuration],
    configured: Callable[[PurePosixPath], bool],
) -> tuple[Command, ...] | None:
    """The commands of ``action`` on ``configurations``, in order; ``configured``: whether a build folder has a cache
    (a fresh runner: never). A configure preset shared by configurations (a multi-config generator) is configured
    once. ``None``: an action that runs no command (a delete)."""
    each = [step.presets_of(c) for c in configurations]
    configures = tuple(dict.fromkeys(p.configure for p in each))

    def configure_all(fresh: bool = False) -> list[Command]:
        return [_configure(step, next(p for p in each if p.configure == name), fresh=fresh) for name in configures]

    def configured_first() -> list[Command]:
        """The configures of the build folders without a cache, each once."""
        missing = [p for p in each if not configured(_built_in(step, p.configuration))]
        return [_configure(step, p) for p in {p.configure: p for p in missing}.values()]

    if action == RUN:
        return (*configure_all(), *_run(step.order, each))
    if action in (CONFIGURE, FRESH):
        return tuple(configure_all(fresh=action == FRESH))
    if action == BUILD:
        return (*configured_first(), *(_build(Phase.BUILD, p, p.build) for p in each))
    if action == INSTALL:
        return (*configured_first(), *(_build(Phase.INSTALL, p, p.install) for p in each))
    if action == TEST:
        return tuple(_test(p) for p in each)
    if action == CLEAN:
        built = [p for p in each if configured(_built_in(step, p.configuration))]
        return tuple(_build(Phase.CLEAN, p, p.build, "--target", "clean") for p in {p.build: p for p in built}.values())
    return None


def _run(order: BuildOrder, each: Sequence[ConfigurationPresets]) -> tuple[Command, ...]:
    """Build, install and test ``each`` (configured), in ``order``."""
    phases: tuple[Callable[[ConfigurationPresets], Command], ...] = (
        lambda p: _build(Phase.BUILD, p, p.build),
        lambda p: _build(Phase.INSTALL, p, p.install),
        _test,
    )
    if order is BuildOrder.BY_CONFIGURATION:
        return tuple(phase(p) for p in each for phase in phases)
    return tuple(phase(p) for phase in phases for p in each)


def _built_in(step: CsCMakeBuild, configuration: Configuration) -> PurePosixPath:
    folder = step.build_folder(configuration)
    assert folder is not None  # validated: a named source in a variant
    return folder


def source_step(steps: Sequence[Step], source: FromCheckout, build: Step) -> Step | None:
    """The step ``source`` names: in the build's scope, else the common one (as a need)."""
    for scope in (build.scope, COMMON):
        found = next((s for s in steps if s.id == source.step_id and s.scope == scope), None)
        if found is not None:
            return found
    return None


def name_sources(steps: Sequence[Step], project_name: str) -> tuple[Step, ...]:
    """The steps with each build's ``source_name``: a checkout's folder name (as chosen), or ``project_name`` for
    the project itself. A source that is not a checkout is left unnamed: ``validate_against`` reports it."""
    named: list[Step] = []
    for step in steps:
        if isinstance(step, SourcedBuild):
            name: str | None = project_name
            if isinstance(step.source, FromCheckout):
                found = source_step(steps, step.source, step)
                name = found.folder.name if isinstance(found, Checkout) else None
            step = dataclasses.replace(step, source_name=name)
        named.append(step)
    return tuple(named)
