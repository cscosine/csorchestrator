"""The smoke project (plan section 5): fake steps, offline, for the engine, the CLI, and the TUI / GUI by hand.

    csorchestrator --recipe tests/smoke/smoke_recipe.py describe -p happy
    csorchestrator --recipe tests/smoke/smoke_recipe.py run -p happy      # writes in tests/smoke/_csw only

    csorchestrator --recipe tests/smoke/smoke_recipe.py run -p checkout   # then edit tests/smoke/_csw/src/main

The checkouts clone from bare repositories made in ``_csw/remotes`` (``remotes.py``, run by the step ``remotes``):
``checkout`` clones and updates, and keeps a dirty clone and one on a feature branch with a warning;
``checkout-faults`` fails on the same cases under ``update``. It grows with the slices (tiny csCMake projects, a
local release store).
"""

import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath

from csorchestrator.api.extension import Extension
from csorchestrator.api.recipe import Recipe
from csorchestrator.backends.local import LocalContext
from csorchestrator.domain.checkout import Checkout, CheckoutMode
from csorchestrator.domain.claims import Claim, File
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.profile import Profile, Selection, TagTarget
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Action, Step

NAP = Action(name="nap", description="a short sleep instead of the long one")
CLEAN = Action(name="clean", description="delete the file the step wrote", effects=frozenset({Effect.DESTRUCTIVE}))
OUTPUT = "smoke-output.txt"
HERE = Path(__file__).resolve().parent
REMOTES = HERE / "_csw" / "remotes"
ORIGIN = (REMOTES / "origin.git").as_uri()
CASES = PurePosixPath("src/cases")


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


def _case(case: str, mode: CheckoutMode, tags: frozenset[str]) -> Checkout:
    return Checkout(
        id=f"repo/{case}", url=ORIGIN, ref="main", folder=CASES / case, mode=mode, needs=("cases",), tags=tags
    )


def create_recipe() -> Recipe:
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
            Remotes(id="remotes", title="The bare remotes", folder=REMOTES, tags=CHECKOUT | CHECKOUT_FAULTS),
            Cases(
                id="cases",
                title="A developer's clones",
                origin=REMOTES / "origin.git",
                folder=CASES,
                needs=("remotes",),
                tags=CHECKOUT | CHECKOUT_FAULTS,
            ),
            Checkout(
                id="repo/main",
                url=ORIGIN,
                ref="main",
                folder=PurePosixPath("src/main"),
                needs=("remotes",),
                tags=CHECKOUT,
            ),
            Checkout(
                id="repo/tag",
                url=ORIGIN,
                ref="v0.0.1",
                folder=PurePosixPath("src/tag"),
                needs=("remotes",),
                tags=CHECKOUT,
            ),
            Checkout(
                id="repo/dev",
                url=ORIGIN,
                ref="dev",
                folder=PurePosixPath("src/dev"),
                depth=1,
                needs=("remotes",),
                tags=CHECKOUT,
            ),
            _case("dirty-keep", CheckoutMode.KEEP, CHECKOUT),
            _case("feature-keep", CheckoutMode.KEEP, CHECKOUT),
            _case("dirty-update", CheckoutMode.UPDATE, CHECKOUT_FAULTS),
            _case("feature-update", CheckoutMode.UPDATE, CHECKOUT_FAULTS),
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
        ),
    )


if __name__ == "__main__":
    from csorchestrator.application.cli import main

    sys.exit(main(recipe=create_recipe(), script=Path(__file__)))
