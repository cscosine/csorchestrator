"""The smoke project (plan section 5): fake steps, offline, for the engine, the CLI, and the TUI / GUI by hand.

    csorchestrator --recipe tests/smoke/smoke_recipe.py describe -p happy
    csorchestrator --recipe tests/smoke/smoke_recipe.py run -p happy      # writes in tests/smoke/_csw only

    csorchestrator --recipe tests/smoke/smoke_recipe.py run -p checkout   # then edit tests/smoke/_csw/src/main

    csorchestrator --recipe tests/smoke/smoke_recipe.py run -p build-all-debug  # csCMake from GitHub, then builds

The checkouts clone from bare repositories made in ``_csw/remotes`` (``remotes.py``, run by the step ``remotes``):
``checkout`` clones and updates, and keeps a dirty clone and one on a feature branch with a warning;
``checkout-faults`` fails on the same cases under ``update``.

The builds: three tiny csCMake projects in ``projects/`` (``smokeA`` <- ``smokeB`` <- ``smokeApp``), published to
bare repositories by the step ``projects``, checked out in ``<workspace>/src`` (csCMake's ``src`` layout) and built
in this host's variant after csCMake's checkout (``builds``: every configuration; ``build-all-debug``: debug).
It grows with the slices (a local release store).
"""

import platform
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath

from csorchestrator.api.extension import Extension
from csorchestrator.api.recipe import Recipe
from csorchestrator.backends.local import LocalContext
from csorchestrator.domain.checkout import Checkout, CheckoutMode
from csorchestrator.domain.claims import Claim, File
from csorchestrator.domain.configuration import OnlyConfigurations
from csorchestrator.domain.cscmake_build import FromCheckout
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.platform import Architecture, Compiler, CompilerVersion, Generator, Host, OsVersion
from csorchestrator.domain.profile import Profile, Selection, TagTarget
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Action, Step
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE

NAP = Action(name="nap", description="a short sleep instead of the long one")
CLEAN = Action(name="clean", description="delete the file the step wrote", effects=frozenset({Effect.DESTRUCTIVE}))
OUTPUT = "smoke-output.txt"
HERE = Path(__file__).resolve().parent
REMOTES = HERE / "_csw" / "remotes"
CASES = PurePosixPath("src/cases")
PROJECTS = HERE / "projects"
CSCMAKE_URL = "https://github.com/cscosine/csCMake.git"
CSCMAKE_REF = "feature/src-layout"
"""csCMake with the ``src`` layout: its branch until csCMake 1.4.0 is released."""


class SmokeCode(StrEnum):
    FAIL = "smoke.fail"


@dataclass(frozen=True, kw_only=True)
class Sleep(Step):
    """Sleeps, stoppable at once; ``nap``: a short one."""

    seconds: float


@dataclass(frozen=True, kw_only=True)
class Shell(Step):
    """Writes a file with a command; ``clean`` deletes it (destructive: confirmed first)."""

    text: str

    def claims(self) -> tuple[Claim, ...]:
        return (Claim(File(PurePosixPath(OUTPUT)), self.text),)


@dataclass(frozen=True, kw_only=True)
class LongOutput(Step):
    """Many lines, fast: the log panes must keep up."""

    lines: int


@dataclass(frozen=True, kw_only=True)
class Fail(Step):
    pass


@dataclass(frozen=True, kw_only=True)
class Remotes(Step):
    """The bare repository the checkouts clone from, unless it is there."""

    folder: Path


@dataclass(frozen=True, kw_only=True)
class Cases(Step):
    """Clones in the cases of a developer's checkout (dirty, on a feature branch), made again at each run."""

    origin: Path
    folder: PurePosixPath


@dataclass(frozen=True, kw_only=True)
class Projects(Step):
    """The smoke projects published to bare repositories, one per folder of ``sources``: a changed file is a new
    commit."""

    sources: Path
    folder: Path


@dataclass(frozen=True, kw_only=True)
class Raise(Step):
    """A bug in a handler: a bug report, never a crash."""


smoke = Extension("smoke")
"""The fake steps run locally only: the GitHub backend has no handler for them."""


@smoke.local.handles(Sleep)
def _sleep(step: Sleep, context: LocalContext) -> Result[None]:
    seconds = 0.2 if context.action == NAP else step.seconds
    ticks = max(1, int(seconds / 0.1))
    for tick in range(ticks):
        context.output(f"{tick + 1}/{ticks}")
        if context.info.token.sleep(seconds / ticks):
            break
    return Result.success(None)


@smoke.local.handles(Shell)
def _shell(step: Shell, context: LocalContext) -> Result[None]:
    path = context.info.workspace / OUTPUT
    if context.action == CLEAN:
        path.unlink(missing_ok=True)
        context.output(f"deleted {path}")
        return Result.success(None)
    script = f"from pathlib import Path; Path({str(path)!r}).write_text({step.text!r}); print('wrote', {str(path)!r})"
    return context.run([sys.executable, "-c", script])


@smoke.local.handles(LongOutput)
def _long_output(step: LongOutput, context: LocalContext) -> Result[None]:
    return context.run([sys.executable, "-c", f"for i in range({step.lines}): print(f'line {{i}}')"])


@smoke.local.handles(Remotes)
def _remotes(step: Remotes, context: LocalContext) -> Result[None]:
    return context.run([sys.executable, str(HERE / "remotes.py"), "origin", str(step.folder)])


@smoke.local.handles(Cases)
def _cases(step: Cases, context: LocalContext) -> Result[None]:
    folder = context.info.workspace / step.folder
    return context.run([sys.executable, str(HERE / "remotes.py"), "cases", str(step.origin), str(folder)])


@smoke.local.handles(Projects)
def _projects(step: Projects, context: LocalContext) -> Result[None]:
    return context.run([sys.executable, str(HERE / "remotes.py"), "projects", str(step.sources), str(step.folder)])


@smoke.local.handles(Fail)
def _fail(step: Fail, context: LocalContext) -> Result[None]:
    return Result.failure(
        [Diagnostic.error(SmokeCode.FAIL, "failed on purpose", step=step.key, hint="the smoke step Fail")]
    )


@smoke.local.handles(Raise)
def _raise(step: Raise, context: LocalContext) -> Result[None]:
    raise RuntimeError("a bug on purpose (the smoke step Raise)")


HAPPY = frozenset({"happy"})
CHECKOUT, CHECKOUT_FAULTS = frozenset({"checkout"}), frozenset({"checkout-faults"})
BUILDS = frozenset({"builds"})
CHAIN = ("smokeA", "smokeB", "smokeApp")
"""The smoke projects, each built after the one before."""


def host_variant() -> Variant:
    """This host's csCMake variant, guessed (S4 replaces it with the variants a host can run): the default compiler
    and generator of the host."""
    machine = platform.machine().lower()
    architecture = Architecture.ARM64 if machine in ("arm64", "aarch64") else Architecture.X64
    match sys.platform:
        case "darwin":
            major = platform.mac_ver()[0].split(".")[0]
            os_version = OsVersion.MACOS_26 if major == "26" else OsVersion.MACOS_15
            return cscmake.variant(Host.MACOS, os_version, architecture, Compiler.APPLE_CLANG, Generator.NINJA)
        case "win32":
            return cscmake.variant(
                Host.WINDOWS,
                OsVersion.WINDOWS_10,
                architecture,
                Compiler.MSVC,
                Generator.VISUAL_STUDIO_2022,
                compiler_version=CompilerVersion.MSVC_2022,
            )
        case _:
            release = platform.freedesktop_os_release() if hasattr(platform, "freedesktop_os_release") else {}
            known = {v.value: v for v in OsVersion}
            os_version = known.get(f"ubuntu{release.get('VERSION_ID', '')}", OsVersion.UBUNTU_24_04)
            return cscmake.variant(Host.LINUX, os_version, architecture, Compiler.GCC, Generator.NINJA)


def _projects_step(remotes: Path) -> Projects:
    return Projects(id="projects", title="The smoke projects' remotes", sources=PROJECTS, folder=remotes, tags=BUILDS)


def _build_checkouts(remotes: Path) -> tuple[Checkout, ...]:
    """csCMake and the smoke projects: listed with the other checkouts, so the tree shows them together."""
    cscmake_checkout = Checkout(
        id="csCMake", url=CSCMAKE_URL, ref=CSCMAKE_REF, folder=PurePosixPath("csCMake"), depth=1, tags=BUILDS
    )
    projects = (
        Checkout(
            id=name,
            url=(remotes / f"{name}.git").as_uri(),
            ref="main",
            folder=PurePosixPath("src") / name,
            needs=("projects",),
            tags=BUILDS,
        )
        for name in CHAIN
    )
    return (cscmake_checkout, *projects)


def _builds() -> tuple[Step, ...]:
    """The smoke projects built in this host's variant, each after the one before."""
    variant = host_variant()
    return tuple(
        cscmake.build(
            id=f"build/{name}",
            source=FromCheckout(name),
            variant=variant,
            configurations=(DEBUG, RELEASE),
            cscmake="csCMake",
            needs=(f"build/{before}",) if before is not None else (),
            tags=BUILDS,
        )
        for before, name in zip((None, *CHAIN), CHAIN, strict=False)
    )


def _case(origin: str, case: str, mode: CheckoutMode, tags: frozenset[str]) -> Checkout:
    return Checkout(
        id=f"repo/{case}", url=origin, ref="main", folder=CASES / case, mode=mode, needs=("cases",), tags=tags
    )


def create_recipe() -> Recipe:
    return recipe(REMOTES)


def recipe(remotes: Path) -> Recipe:
    """The smoke recipe with its bare repositories in ``remotes`` (a test's own folder)."""
    origin = (remotes / "origin.git").as_uri()
    return Recipe(
        name="smoke",
        steps=(
            Sleep(id="sleep", title="Sleep a while", seconds=2.0, tags=HAPPY, extras=(NAP,)),
            Shell(id="shell", title="Write a file", text="smoke", tags=HAPPY, extras=(CLEAN,)),
            LongOutput(id="long-output", lines=2000, tags=HAPPY),
            LongOutput(id="build", lines=5, tags=HAPPY, scope=PerVariant(Variant("debug")), needs=("shell",)),
            LongOutput(id="build", lines=5, tags=HAPPY, scope=PerVariant(Variant("release")), needs=("shell",)),
            Fail(id="fault/fail", tags=frozenset({"faults"})),
            Raise(id="fault/raise", tags=frozenset({"faults"})),
            Remotes(id="remotes", title="The bare remotes", folder=remotes, tags=CHECKOUT | CHECKOUT_FAULTS),
            Cases(
                id="cases",
                title="A developer's clones",
                origin=remotes / "origin.git",
                folder=CASES,
                needs=("remotes",),
                tags=CHECKOUT | CHECKOUT_FAULTS,
            ),
            _projects_step(remotes),
            Checkout(
                id="repo/main",
                url=origin,
                ref="main",
                folder=PurePosixPath("src/main"),
                needs=("remotes",),
                tags=CHECKOUT,
            ),
            Checkout(
                id="repo/tag",
                url=origin,
                ref="v0.0.1",
                folder=PurePosixPath("src/tag"),
                needs=("remotes",),
                tags=CHECKOUT,
            ),
            Checkout(
                id="repo/dev",
                url=origin,
                ref="dev",
                folder=PurePosixPath("src/dev"),
                depth=1,
                needs=("remotes",),
                tags=CHECKOUT,
            ),
            _case(origin, "dirty-keep", CheckoutMode.KEEP, CHECKOUT),
            _case(origin, "feature-keep", CheckoutMode.KEEP, CHECKOUT),
            _case(origin, "dirty-update", CheckoutMode.UPDATE, CHECKOUT_FAULTS),
            _case(origin, "feature-update", CheckoutMode.UPDATE, CHECKOUT_FAULTS),
            *_build_checkouts(remotes),
            *_builds(),
        ),
        extensions=(smoke,),
        profiles=(
            Profile(
                name="happy", description="every step that succeeds", selections=(Selection(target=TagTarget("happy")),)
            ),
            Profile(
                name="faults", description="a failure, then a bug", selections=(Selection(target=TagTarget("faults")),)
            ),
            Profile(
                name="checkout",
                description="clone and update; a dirty clone and a feature branch kept with a warning",
                selections=(Selection(target=TagTarget("checkout")),),
            ),
            Profile(
                name="checkout-faults",
                description="a dirty clone and a feature branch fail under update",
                selections=(Selection(target=TagTarget("checkout-faults")),),
            ),
            Profile(
                name="builds",
                description="csCMake and the smoke projects checked out, then built in every configuration",
                selections=(Selection(target=TagTarget("builds")),),
            ),
            Profile(
                name="build-all-debug",
                description="as builds, in the debug configuration only",
                selections=(
                    Selection(target=TagTarget("builds"), configurations=OnlyConfigurations(frozenset({DEBUG}))),
                ),
            ),
        ),
    )


if __name__ == "__main__":
    from csorchestrator.application.cli import main

    sys.exit(main(recipe=create_recipe(), script=Path(__file__)))
