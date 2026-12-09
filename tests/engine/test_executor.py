import json
import threading
from collections.abc import Sequence
from pathlib import Path

import pytest

from csorchestrator.backends.backend import BackendCode, BackendRun, Places, RunInfo
from csorchestrator.backends.local import LocalBackend, LocalCode, LocalContext, LocalRun
from csorchestrator.domain.claims import ClaimCode, ClaimTable
from csorchestrator.domain.configuration import Configuration, OnlyConfigurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.events import (
    RunEvent,
    RunFinished,
    RunNotice,
    RunStarted,
    Status,
    StepFinished,
    StepOutput,
    StepReused,
    StepSkipped,
    StepStarted,
)
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Plan, PlanEntry, SkipReason, make_plan
from csorchestrator.domain.profile import ALL, NamedActions, Profile, Selection, StepTarget
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Action, Step
from csorchestrator.engine import executor as executor_module
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.executor import Executor, concurrent_groups
from csorchestrator.engine.guard import EngineCode
from csorchestrator.engine.run_record import RunRecordSink
from csorchestrator.foundation.cancel import CancellationToken
from tests.engine.fakes import (
    BARRIERS,
    Checkout,
    Configured,
    Echo,
    Fail,
    FakeCode,
    Meet,
    Raise,
    Shell,
    Unhandled,
    Unpack,
    backend,
)


def _plan(steps: list[Step], profile: Profile = ALL) -> Plan:
    result = make_plan(steps, profile)
    assert result.ok and result.value is not None
    return result.value


def _run(
    tmp_path: Path, steps: list[Step], profile: Profile = ALL, on: LocalBackend = backend
) -> tuple[list[RunEvent], Executor[LocalContext]]:
    bus = EventBus()
    events: list[RunEvent] = []
    bus.subscribe(events.append)
    executor = Executor(plan=_plan(steps, profile), backend=on, bus=bus, workspace=tmp_path)
    executor.run()
    return events, executor


def _kinds(events: list[RunEvent]) -> list[str]:
    return [type(e).__name__ for e in events]


def _finished(events: list[RunEvent]) -> RunFinished:
    last = events[-1]
    assert isinstance(last, RunFinished)
    return last


def test_a_successful_run(tmp_path: Path) -> None:
    steps: list[Step] = [Echo(id="a", lines=("1", "2"), extras=(Action(name="extra"),)), Echo(id="b")]
    profile = Profile(
        name="p",
        selections=(
            Selection(target=StepTarget("a"), actions=NamedActions(("run", "extra"))),
            Selection(target=StepTarget("b")),
        ),
    )
    events, executor = _run(tmp_path, steps, profile)
    assert _kinds(events) == ["RunStarted"] + ["StepStarted", "StepOutput", "StepOutput", "StepFinished"] * 2 + [
        "StepStarted",
        "StepOutput",
        "StepFinished",
        "RunFinished",
    ]
    assert [e.line for e in events if isinstance(e, StepOutput)] == [
        "run: 1",
        "run: 2",
        "extra: 1",
        "extra: 2",
        "run: hello",
    ]
    assert _finished(events).status is Status.SUCCESS
    assert {e.run_id for e in events} == {executor.run_id}


def test_a_failure_skips_the_rest(tmp_path: Path) -> None:
    events, _ = _run(tmp_path, [Echo(id="a"), Fail(id="b"), Echo(id="c"), Checkout(id="d", repo="r", folder="d")])
    b = next(e for e in events if isinstance(e, StepFinished) and e.step == StepKey("b"))
    assert b.status is Status.FAILED and b.diagnostics[0].code is FakeCode.FAIL
    skipped = [(e.step.id, e.reason) for e in events if isinstance(e, StepSkipped)]
    assert skipped == [("c", SkipReason.EARLIER_FAILURE), ("d", SkipReason.EARLIER_FAILURE)]
    assert _finished(events).status is Status.FAILED


def test_a_step_not_in_the_profile_is_skipped_with_the_reason(tmp_path: Path) -> None:
    profile = Profile(name="only-b", selections=(Selection(target=StepTarget("b")),))
    events, _ = _run(tmp_path, [Echo(id="a"), Echo(id="b")], profile)
    skipped = next(e for e in events if isinstance(e, StepSkipped))
    assert (skipped.step.id, skipped.reason) == ("a", SkipReason.NOT_IN_PROFILE)


def test_the_same_checkout_in_two_variants_runs_once(tmp_path: Path) -> None:
    steps: list[Step] = [
        Checkout(id="checkout/core", repo="csCore", folder="src/core", scope=PerVariant(Variant("linux"))),
        Checkout(id="checkout/core", repo="csCore", folder="src/core", scope=PerVariant(Variant("mac"))),
    ]
    events, _ = _run(tmp_path, steps)
    assert [e.line for e in events if isinstance(e, StepOutput)] == ["cloning csCore"]
    reused = next(e for e in events if isinstance(e, StepReused))
    assert (reused.step.describe(), reused.by.describe()) == ("checkout/core [mac]", "checkout/core [linux]")
    assert _finished(events).status is Status.SUCCESS


def test_a_live_claim_conflict_fails_the_step(tmp_path: Path) -> None:
    steps: list[Step] = [
        Checkout(id="checkout/core", repo="csCore", folder="src/core"),
        Unpack(id="unpack/x", folder="src/core/x", content="archive x"),
    ]
    events, _ = _run(tmp_path, steps)
    unpack = next(e for e in events if isinstance(e, StepFinished) and e.step == StepKey("unpack/x"))
    assert unpack.status is Status.FAILED and [d.code for d in unpack.diagnostics] == [ClaimCode.CONFLICT]


def test_an_exception_in_a_handler_is_a_report_not_a_crash(tmp_path: Path) -> None:
    events, _ = _run(tmp_path, [Raise(id="a"), Echo(id="b")])
    a = next(e for e in events if isinstance(e, StepFinished))
    assert a.status is Status.FAILED
    diagnostic = a.diagnostics[0]
    assert diagnostic.code is EngineCode.INTERNAL_ERROR and "RuntimeError: boom" in diagnostic.message
    assert diagnostic.hint is not None and diagnostic.hint.startswith("bug report: ")
    report = Path(diagnostic.hint.removeprefix("bug report: "))
    assert "RuntimeError: boom" in report.read_text(encoding="utf-8")
    assert _finished(events).status is Status.FAILED


def test_a_missing_handler_stops_before_anything_runs(tmp_path: Path) -> None:
    events, _ = _run(tmp_path, [Echo(id="a"), Unhandled(id="b")])
    assert _kinds(events) == ["RunStarted", "RunFinished"]
    finished = _finished(events)
    assert finished.status is Status.FAILED
    assert finished.diagnostics[0].code is BackendCode.HANDLER_MISSING and finished.diagnostics[0].step == StepKey("b")


class _Picky(LocalBackend):
    """A backend with its own preflight check, and a failing end."""

    def check(self, selected: Sequence[PlanEntry], places: Places) -> tuple[Diagnostic, ...]:
        if any(e.step.id == "needs-a-tool" for e in selected):
            return (Diagnostic.error(FakeCode.FAIL, "the tool is not installed", step=StepKey("needs-a-tool")),)
        return ()

    def begin(self, info: RunInfo) -> LocalRun:
        if info.plan.entry(StepKey("crash-begin")) is not None:
            raise OSError("cannot start")
        return _PickyRun(info)


class _PickyRun(LocalRun):
    def finish(self, status: Status) -> Result[None]:
        return Result.failure([Diagnostic.error(FakeCode.FAIL, "cannot write the output")])


def _picky() -> _Picky:
    picky = _Picky("picky")
    picky.handles(Step)(lambda step, context: Result.success(None))
    return picky


def test_the_backend_check_runs_before_anything(tmp_path: Path) -> None:
    events, _ = _run(tmp_path, [Step(id="a"), Step(id="needs-a-tool")], on=_picky())
    assert _kinds(events) == ["RunStarted", "RunFinished"]
    assert [d.message for d in _finished(events).diagnostics] == ["the tool is not installed"]


def test_the_backend_start_and_end_are_guarded(tmp_path: Path) -> None:
    events, _ = _run(tmp_path, [Step(id="crash-begin")], on=_picky())
    assert _finished(events).status is Status.FAILED
    assert [d.code for d in _finished(events).diagnostics] == [EngineCode.INTERNAL_ERROR]
    events, _ = _run(tmp_path, [Step(id="a")], on=_picky())
    assert _finished(events).status is Status.FAILED
    assert [d.message for d in _finished(events).diagnostics] == ["cannot write the output"]


def test_a_failing_sink_is_told_at_once_and_in_the_result(tmp_path: Path) -> None:
    bus = EventBus()
    events: list[RunEvent] = []

    def broken(event: RunEvent) -> None:
        if isinstance(event, StepStarted):
            raise KeyError("sink")

    bus.subscribe(broken)
    bus.subscribe(events.append)
    outcome = Executor(plan=_plan([Echo(id="a")]), backend=backend, bus=bus, workspace=tmp_path).run()
    assert outcome.status is Status.SUCCESS  # the run went on
    assert [d.code for d in outcome.diagnostics] == [EngineCode.INTERNAL_ERROR]
    assert "broken" in outcome.diagnostics[0].message
    notice = next(i for i, e in enumerate(events) if isinstance(e, RunNotice))  # told at once, not only at the end
    told = events[notice]
    assert isinstance(events[notice - 1], StepStarted)
    assert isinstance(told, RunNotice) and told.diagnostic == outcome.diagnostics[0]
    assert len(list((tmp_path / ".csorchestrator" / "bug-reports").iterdir())) == 1


def test_stop_from_another_thread_interrupts_and_skips_the_rest(tmp_path: Path) -> None:
    started = threading.Event()
    bus = EventBus()
    events: list[RunEvent] = []
    bus.subscribe(events.append)
    bus.subscribe(lambda e: started.set() if isinstance(e, StepOutput) else None)
    long_script = "import time\nfor i in range(1000):\n    print(i, flush=True)\n    time.sleep(0.05)"
    plan = _plan([Shell(id="long", script=long_script), Echo(id="after")])
    running = Executor(plan=plan, backend=backend, bus=bus, workspace=tmp_path).start()
    assert started.wait(10)
    running.stop()
    outcome = running.join()
    assert outcome.status is Status.INTERRUPTED
    long = next(e for e in events if isinstance(e, StepFinished))
    assert long.status is Status.INTERRUPTED and [d.code for d in long.diagnostics] == [LocalCode.PROCESS_INTERRUPTED]
    after = next(e for e in events if isinstance(e, StepSkipped))
    assert (after.step.id, after.reason) == ("after", SkipReason.STOPPED)


def test_the_run_record(tmp_path: Path) -> None:
    bus = EventBus()
    record = RunRecordSink(tmp_path)
    bus.subscribe(record)
    steps: list[Step] = [
        Checkout(id="c1", repo="r", folder="f"),
        Checkout(id="c2", repo="r", folder="f"),
        Echo(id="a"),
        Fail(id="b"),
        Shell(id="c", script="print(1)"),
    ]
    Executor(plan=_plan(steps), backend=backend, bus=bus, workspace=tmp_path).run()
    assert record.path is not None and record.path.parent.parent == tmp_path / ".csorchestrator" / "runs"
    data = json.loads(record.path.read_text(encoding="utf-8"))
    assert data["profile"] == "all" and data["state"] == "failed" and data["notices"] == []
    assert [(s["step"]["id"], s["status"]) for s in data["steps"]] == [
        ("c1", "success"),
        ("c2", "reused"),
        ("a", "success"),
        ("b", "failed"),
        ("c", "skipped"),
    ]
    assert data["steps"][3]["diagnostics"][0]["code"] == "fake.fail"
    assert data["steps"][4]["reason"] == "earlier-failure"


def test_the_run_record_keeps_the_notices(tmp_path: Path) -> None:
    bus = EventBus()
    record = RunRecordSink(tmp_path)

    def broken(event: RunEvent) -> None:
        if isinstance(event, StepStarted):
            raise KeyError("sink")

    bus.subscribe(broken)
    bus.subscribe(record)
    Executor(plan=_plan([Echo(id="a")]), backend=backend, bus=bus, workspace=tmp_path).run()
    assert record.path is not None
    assert [n["code"] for n in json.loads(record.path.read_text(encoding="utf-8"))["notices"]] == ["internal.error"]


def test_wait_with_a_timeout_while_running(tmp_path: Path) -> None:
    plan = _plan([Shell(id="s", script="import time; time.sleep(30)")])
    running = Executor(plan=plan, backend=backend, bus=EventBus(), workspace=tmp_path).start()
    assert not running.wait(0.05)
    running.stop()
    assert running.wait(10)
    assert running.join().status is Status.INTERRUPTED


def test_events_start_with_run_started(tmp_path: Path) -> None:
    events, _ = _run(tmp_path, [Echo(id="a")])
    assert isinstance(events[0], RunStarted) and events[0].plan.profile is ALL


def test_a_backend_run_is_typed_by_its_context(tmp_path: Path) -> None:
    info = RunInfo(
        run_id="r",
        plan=Plan(profile=ALL, entries=()),
        workspace=tmp_path,
        token=CancellationToken(),
        publish=lambda e: None,
        claims=ClaimTable(),
    )
    run: BackendRun[LocalContext] = backend.begin(info)
    assert isinstance(run.context(Step(id="s"), Action(name="run")), LocalContext)


def test_consecutive_concurrent_steps_without_needs_between_them_are_one_group() -> None:
    steps: list[Step] = [
        Meet(id="a", barrier="x"),
        Meet(id="b", barrier="x"),
        Meet(id="c", barrier="x", needs=("a",)),  # needs one of the group: a new one
        Meet(id="d", barrier="x"),
        Echo(id="e"),
        Meet(id="f", barrier="x"),
    ]
    groups = concurrent_groups(_plan(steps).entries)
    assert [[e.step.id for e in g] for g in groups] == [["a", "b"], ["c", "d"], ["e"], ["f"]]


def test_a_group_runs_at_the_same_time(tmp_path: Path) -> None:
    BARRIERS["three"] = threading.Barrier(3)
    events, _ = _run(tmp_path, [Meet(id=f"m{i}", barrier="three") for i in range(3)])
    assert _finished(events).status is Status.SUCCESS
    started = [e.step.id for e in events if isinstance(e, StepStarted)]
    assert sorted(started) == ["m0", "m1", "m2"]
    first_end = next(i for i, e in enumerate(events) if isinstance(e, StepFinished))
    assert sum(isinstance(e, StepStarted) for e in events[:first_end]) == 3  # all started before one ended


def test_after_a_failure_in_a_group_the_steps_not_started_are_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(executor_module, "CONCURRENT_STEPS", 1)  # one at a time: the order is known
    BARRIERS["one"] = threading.Barrier(1)
    steps: list[Step] = [Meet(id="a", barrier="one", fail=True), Meet(id="b", barrier="one"), Echo(id="c")]
    events, _ = _run(tmp_path, steps)
    skipped = [(e.step.id, e.reason) for e in events if isinstance(e, StepSkipped)]
    assert skipped == [("b", SkipReason.EARLIER_FAILURE), ("c", SkipReason.EARLIER_FAILURE)]
    assert _finished(events).status is Status.FAILED


def test_a_handler_gets_the_configurations_its_action_runs_on(tmp_path: Path) -> None:
    debug = OnlyConfigurations(frozenset({Configuration("debug")}))
    profile = Profile(name="p", selections=(Selection(target=StepTarget("b"), configurations=debug),))
    events, _ = _run(tmp_path, [Configured(id="b")], profile)
    assert [e.line for e in events if isinstance(e, StepOutput)] == ["run: debug"]
    events, _ = _run(tmp_path, [Configured(id="b")])
    assert [e.line for e in events if isinstance(e, StepOutput)] == ["run: debug, release"]
    (started,) = [e for e in events if isinstance(e, StepStarted)]
    assert [c.name for c in started.configurations] == ["debug", "release"]
