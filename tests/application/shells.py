"""What the tests of the TUI and the GUI share: a session of the smoke recipe in a folder of its own; a recipe of
steps with configurations."""

import dataclasses
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from csorchestrator.api.extension import Extension
from csorchestrator.api.recipe import Recipe
from csorchestrator.application.session import Session
from csorchestrator.application.view_model import ViewState
from csorchestrator.backends.local import LocalContext
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.cscmake_build import FromCheckout
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.host import HostPlatform
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.provide_step import ProvideStep
from csorchestrator.domain.providing import ProviderRequest, ProvidingCode
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Action, Step
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG as DEBUG_CONFIGURATION
from csorchestrator.toolbox.cscmake import RELEASE as RELEASE_CONFIGURATION
from tests.smoke import smoke_recipe
from tests.smoke.remotes import TestRepo, make_test_repo

SLEEP, SHELL, LONG = StepKey("sleep"), StepKey("shell"), StepKey("long-output")
DEBUG = StepKey("build", PerVariant(Variant("debug")))
RELEASE = StepKey("build", PerVariant(Variant("release")))


def builds_session(tmp_path: Path) -> Session:
    """Steps with configurations: fake ones that say them, a csCMake build (never run)."""
    project = tmp_path / "project"
    project.mkdir()
    session = Session.open(BUILDS_RECIPE, project, tmp_path / "workspace").value
    assert session is not None
    return session


def smoke_session(tmp_path: Path) -> Session:
    project = tmp_path / "project"
    project.mkdir()
    session = Session.open(smoke_recipe.create_recipe(), project, tmp_path / "workspace").value
    assert session is not None
    return session


ALPHA, BETA, GAMMA = StepKey("alpha"), StepKey("beta"), StepKey("gamma")
CHECKOUTS = (ALPHA, BETA, GAMMA)


def checkout_session(tmp_path: Path) -> tuple[Session, TestRepo]:
    """Three checkouts of a local bare repository (one group: ``checkout``), then a step of the smoke project."""
    repo = make_test_repo(tmp_path / "remote")
    project = tmp_path / "project"
    project.mkdir()
    url = repo.origin.as_uri()
    steps = (
        Checkout(id="alpha", url=url, ref="main", folder=PurePosixPath("src/alpha")),
        Checkout(id="beta", url=url, ref="dev", folder=PurePosixPath("src/beta")),
        Checkout(id="gamma", url=url, ref="v0.0.1", folder=PurePosixPath("src/gamma")),
        smoke_recipe.Sleep(id="sleep", seconds=0.1),
    )
    recipe = Recipe(name="checkouts", steps=steps, extensions=(smoke_recipe.smoke,))
    session = Session.open(recipe, project, tmp_path / "workspace").value
    assert session is not None
    return session, repo


NINJA = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
PARANOID = Configuration("paranoid")
SAY = Action(name="say", description="says the configurations")


@dataclass(frozen=True, kw_only=True)
class Configured(Step):
    """Says the configurations its action runs on."""

    built: tuple[Configuration, ...]

    def configurations(self) -> tuple[Configuration, ...]:
        return self.built


fakes = Extension("fakes")


@fakes.local.handles(Configured)
def _configured(step: Configured, context: LocalContext) -> Result[None]:
    context.output(f"{context.action.name}: " + ", ".join(c.name for c in context.configurations))
    return Result.success(None)


GCC, CLANG = Variant("gcc"), Variant("clang")
TWICE_TAGS = frozenset({"twice"})
ONE = StepKey("one")
TWO = StepKey("two")
PLAIN = StepKey("plain")
FMT_BUILD = cscmake.build(
    id="build/fmt",
    source=FromCheckout("fmt"),
    variant=NINJA,
    configurations=(DEBUG_CONFIGURATION, RELEASE_CONFIGURATION),
    cscmake="csCMake",
)
BUILDS_RECIPE = Recipe(
    name="builds",
    steps=(
        Configured(id="one", built=(DEBUG_CONFIGURATION, RELEASE_CONFIGURATION), extras=(SAY,)),
        Configured(id="two", built=(RELEASE_CONFIGURATION, PARANOID), extras=(SAY,)),
        Configured(id="plain", built=(), extras=(SAY,)),
        *(Configured(id="twice", built=(), scope=PerVariant(v), tags=TWICE_TAGS) for v in (GCC, CLANG)),
        Checkout(id="csCMake", url="file:///csCMake", ref="main", folder=PurePosixPath("csCMake")),
        Checkout(id="fmt", url="file:///fmt", ref="main", folder=PurePosixPath("src/fmt")),
        FMT_BUILD,
    ),
    extensions=(fakes,),
)
FMT = StepKey("build/fmt", PerVariant(NINJA))
TWICE_GCC, TWICE_CLANG = StepKey("twice", PerVariant(GCC)), StepKey("twice", PerVariant(CLANG))


GCC_HERE = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_22_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
CLANG_HERE = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_22_04, Architecture.X64, Compiler.CLANG, Generator.NINJA)
ON_WINDOWS = cscmake.variant(
    Host.WINDOWS, OsVersion.WINDOWS_10, Architecture.X64, Compiler.MSVC, Generator.VISUAL_STUDIO_2022
)
UBUNTU = HostPlatform(
    host=Host.LINUX,
    os_version=OsVersion.UBUNTU_22_04,
    architecture=Architecture.X64,
    compilers=frozenset({Compiler.GCC, Compiler.CLANG}),
    generators=frozenset({Generator.NINJA}),
)
VARIANTS_RECIPE = Recipe(
    name="variants", steps=tuple(Step(id="make", scope=PerVariant(v)) for v in (GCC_HERE, CLANG_HERE, ON_WINDOWS))
)


def variants_session(tmp_path: Path) -> Session:
    """A step in three variants on a fake Ubuntu host: two run here, the Windows one does not."""
    project = tmp_path / "project"
    project.mkdir()
    session = Session.open(VARIANTS_RECIPE, project, tmp_path / "workspace", host=UBUNTU).value
    assert session is not None
    return session


PROVIDE_GCC, PROVIDE_CLANG = (StepKey("provide", PerVariant(v)) for v in (GCC_HERE, CLANG_HERE))
PROVIDERS_RECIPE = Recipe(
    name="providers",
    steps=tuple(
        ProvideStep(
            id="provide", scope=PerVariant(v), requests=(ProviderRequest("tpbl", "1.0.0", ("fmt",)),), system="linux"
        )
        for v in (GCC_HERE, CLANG_HERE)
    ),
)
TAKEN = f"tpbl 1.0.0: {GCC_HERE.name}"
WHY = "the most compatible: another compiler"
NOTE = f"{TAKEN} ({WHY}), from the recipe"


def providers_session(tmp_path: Path) -> Session:
    """A provide step in two variants on a fake Ubuntu host (never run)."""
    project = tmp_path / "project"
    project.mkdir(parents=True)
    session = Session.open(PROVIDERS_RECIPE, project, tmp_path / "workspace", host=UBUNTU).value
    assert session is not None
    return session


def with_pick(state: ViewState) -> ViewState:
    """The state as after a run whose clang provide step took gcc's packages (an info), gcc's own exact."""
    row = state.row(PROVIDE_CLANG)
    picked = Diagnostic.info(ProvidingCode.PICKED, NOTE, step=PROVIDE_CLANG)
    rows = {**state.rows, PROVIDE_CLANG: dataclasses.replace(row, diagnostics=(picked,))}
    return dataclasses.replace(state, rows=rows)
