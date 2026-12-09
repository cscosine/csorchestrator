import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from csorchestrator.backends.backend import BackendCode, Handlers, Places, RunInfo
from csorchestrator.backends.local import LocalBackend, LocalCode, LocalContext
from csorchestrator.domain.claims import Claim, ClaimCode, ClaimTable, Folder
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.events import RunEvent, StepOutput, Stream
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Plan, make_plan
from csorchestrator.domain.profile import ALL, Profile, Selection, StepTarget
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import DEFAULT_ACTION, Step
from csorchestrator.foundation.cancel import CancellationToken


@dataclass(frozen=True, kw_only=True)
class Base(Step):
    pass


@dataclass(frozen=True, kw_only=True)
class Derived(Base):
    pass


def _plan(steps: list[Step]) -> Plan:
    plan = make_plan(steps, ALL).value
    assert plan is not None
    return plan


def _context(
    tmp_path: Path, events: list[RunEvent], token: CancellationToken | None = None, step: Step | None = None
) -> LocalContext:
    info = RunInfo(
        run_id="r",
        plan=Plan(profile=ALL, entries=()),
        workspace=tmp_path,
        token=token or CancellationToken(),
        publish=events.append,
        claims=ClaimTable(),
    )
    return LocalBackend().begin(info).context(step or Step(id="s"), DEFAULT_ACTION)


def test_a_subclass_uses_its_parents_handler() -> None:
    backend = LocalBackend()

    @backend.handles(Base)
    def run_base(step: Base, context: LocalContext) -> Result[None]:
        return Result.success(None)

    assert backend.handlers.handler_for(Derived(id="d")) is run_base
    assert backend.handler_for(Step(id="plain")) is None and backend.handler_for(Derived(id="d")) is not None


def test_preflight_needs_a_handler_for_every_selected_step() -> None:
    backend = LocalBackend()
    backend.handles(Base)(lambda step, context: Result.success(None))
    places = Places(workspace=Path("w"))
    assert backend.preflight(_plan([Base(id="a"), Derived(id="b")]), places) == ()
    (missing,) = backend.preflight(_plan([Base(id="a"), Step(id="c")]), places)
    assert (missing.code, missing.step) == (BackendCode.HANDLER_MISSING, StepKey("c"))


def test_the_check_of_a_kind_runs_on_its_selected_steps_before_the_run() -> None:
    backend = LocalBackend()
    backend.handles(Base)(lambda step, context: Result.success(None))
    seen: list[tuple[str, Places]] = []

    @backend.handlers.checks(Base)
    def check(step: Base, places: Places) -> tuple[Diagnostic, ...]:
        seen.append((step.id, places))
        return (Diagnostic.error(BackendCode.HANDLER_MISSING, "no tool"),) if step.id == "b" else ()

    places = Places(workspace=Path("w"), project=Path("p"))
    profile = Profile(name="p", selections=(Selection(target=StepTarget("a")), Selection(target=StepTarget("b"))))
    plan = make_plan([Base(id="a"), Derived(id="b"), Base(id="skipped")], profile).value
    assert plan is not None
    assert [d.message for d in backend.preflight(plan, places)] == ["no tool"]
    assert seen == [("a", places), ("b", places)]  # a subclass too; never a step not selected
    combined = Handlers.combine("local", [("me", backend.handlers)]).value
    assert combined is not None and combined.check_for(Derived(id="d")) is check


def test_context_output_run_and_scope(tmp_path: Path) -> None:
    events: list[RunEvent] = []
    step = Step(id="s", scope=PerVariant(Variant("linux")))
    context = _context(tmp_path, events, step=step)
    assert context.scope == PerVariant(Variant("linux")) and context.run_state.info is context.info
    context.output("hello")
    assert context.run([sys.executable, "-c", "import sys; print('x'); print('y', file=sys.stderr)"]).ok
    outputs = [(e.line, e.stream) for e in events if isinstance(e, StepOutput)]
    assert outputs[0] == ("hello", Stream.STDOUT)
    assert sorted(outputs[1:], key=lambda o: o[0]) == [("x", Stream.STDOUT), ("y", Stream.STDERR)]


def test_context_run_errors(tmp_path: Path) -> None:
    context = _context(tmp_path, [])
    assert context.run(["csorchestrator-no-such-tool"]).errors[0].code is LocalCode.PROCESS_START
    missing = context.run([sys.executable, "-c", "print(1)"], cwd=tmp_path / "missing")
    assert missing.errors[0].code is LocalCode.PROCESS_FOLDER and "no such folder" in missing.errors[0].message
    failed = context.run([sys.executable, "-c", "raise SystemExit(2)"])
    assert failed.errors[0].code is LocalCode.PROCESS_EXIT and "code 2" in failed.errors[0].message


def test_context_run_after_a_stop_is_not_ok(tmp_path: Path) -> None:
    token = CancellationToken()
    token.cancel()
    result = _context(tmp_path, [], token).run([sys.executable, "-c", "print(1)"])
    assert not result.ok and [d.code for d in result.errors] == [LocalCode.PROCESS_INTERRUPTED]


def test_a_live_claim_is_checked_at_once(tmp_path: Path) -> None:
    first = _context(tmp_path, [])
    assert first.claim(Claim(Folder(PurePosixPath("src/a")), "git a")).ok
    second = LocalBackend().begin(first.info).context(Step(id="t"), DEFAULT_ACTION)
    result = second.claim(Claim(Folder(PurePosixPath("src/a")), "git b"))
    assert [d.code for d in result.errors] == [ClaimCode.CONFLICT] and second.claim_problems == result.errors
