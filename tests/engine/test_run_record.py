import json
from pathlib import Path

from csorchestrator.domain.events import RunFinished, RunStarted, Status, StepOutput, StepStarted
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Plan, make_plan
from csorchestrator.domain.profile import NamedActions, Profile, Selection, StepTarget
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Action, Step
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.executor import Executor
from csorchestrator.engine.history import RunHistory
from csorchestrator.engine.run_record import Numbering, RunRecordSink, RunState, log_name
from tests.engine.fakes import Configured, Echo, Shell, backend


def _plan(steps: list[Step], profile: Profile) -> Plan:
    result = make_plan(steps, profile)
    assert result.value is not None
    return result.value


def test_log_names() -> None:
    assert log_name(Numbering(1, 1), 3, 1, StepKey("shell"), "run") == "3.1-shell.run.log"
    numbering = Numbering(3, 2)
    assert log_name(numbering, 7, 2, StepKey("build/csCore", PerVariant(Variant("debug"))), "install") == (
        "007.02-build_csCore [debug].install.log"
    )
    assert log_name(numbering, 1, 1, StepKey('a<b>:c"|?*\\\x01. '), "x") == "001.01-a_b__c______.x.log"


def test_the_numbering_of_a_plan() -> None:
    steps: list[Step] = [Echo(id=f"s{i}") for i in range(10)]
    steps.append(Echo(id="many", extras=tuple(Action(name=f"x{i}") for i in range(10))))
    every = tuple(f"x{i}" for i in range(10))
    profile = Profile(
        name="p",
        selections=(
            Selection(target=StepTarget("s0")),
            Selection(target=StepTarget("many"), actions=NamedActions(("run", *every))),
        ),
    )
    assert Numbering.of(_plan(steps, profile)) == Numbering(2, 2)  # 11 steps, 11 actions


def test_the_run_folder_numbers_the_logs_in_the_order_they_ran(tmp_path: Path) -> None:
    steps: list[Step] = [
        Echo(id="a"),
        Echo(id="b", lines=("1", "2"), extras=(Action(name="extra"),)),
        Shell(id="quiet", script="pass"),
    ]
    profile = Profile(
        name="p",
        selections=(
            Selection(target=StepTarget("b"), actions=NamedActions(("extra", "run"))),
            Selection(target=StepTarget("quiet")),
        ),
    )
    record = RunRecordSink(tmp_path)
    bus = EventBus()
    bus.subscribe(record)
    Executor(plan=_plan(steps, profile), backend=backend, bus=bus, workspace=tmp_path).run()
    assert record.folder is not None and record.path == record.folder / "record.json"
    logs = record.folder / "logs"
    assert sorted(p.name for p in logs.iterdir()) == ["2.1-b.extra.log", "2.2-b.run.log"]
    assert (logs / "2.2-b.run.log").read_text(encoding="utf-8") == "run: 1\nrun: 2\n"
    data = json.loads(record.path.read_text(encoding="utf-8"))
    assert [(s["number"], s.get("action_number"), s["status"], s.get("log")) for s in data["steps"]] == [
        (1, None, "skipped", None),
        (2, 1, "success", "logs/2.1-b.extra.log"),
        (2, 2, "success", "logs/2.2-b.run.log"),
        (3, 1, "success", None),  # no output, no log
    ]


def test_the_record_says_running_until_the_end(tmp_path: Path) -> None:
    seen: list[str] = []
    record = RunRecordSink(tmp_path)
    bus = EventBus()
    bus.subscribe(record)
    bus.subscribe(lambda event: seen.append(json.loads(record.path.read_text())["state"]) if record.path else None)
    profile = Profile(name="p", selections=(Selection(target=StepTarget("a")),))
    Executor(plan=_plan([Echo(id="a")], profile), backend=backend, bus=bus, workspace=tmp_path).run()
    assert seen[0] == RunState.RUNNING.value and seen[-1] == RunState.SUCCESS.value


def test_a_log_still_open_at_the_end_is_closed(tmp_path: Path) -> None:
    """A run that ends without the step's end (a guard of the executor): its log is complete all the same."""
    profile = Profile(name="p", selections=(Selection(target=StepTarget("a")),))
    record = RunRecordSink(tmp_path)
    key = StepKey("a")
    record(RunStarted(run_id="r", plan=_plan([Echo(id="a")], profile)))
    record(StepStarted(run_id="r", step=key, action="run"))
    record(StepOutput(run_id="r", step=key, line="last words"))
    record(RunFinished(run_id="r", status=Status.FAILED, duration_s=1.0))
    assert (tmp_path / ".csorchestrator/runs/r/logs/1.1-a.run.log").read_text(encoding="utf-8") == "last words\n"


def test_the_record_keeps_the_configurations_of_an_action(tmp_path: Path) -> None:
    profile = Profile(name="p", selections=(Selection(target=StepTarget("b")), Selection(target=StepTarget("a"))))
    record = RunRecordSink(tmp_path)
    bus = EventBus()
    bus.subscribe(record)
    steps: list[Step] = [Configured(id="b"), Echo(id="a")]
    Executor(plan=_plan(steps, profile), backend=backend, bus=bus, workspace=tmp_path).run()
    read = RunHistory(tmp_path).find(None)
    assert read.value is not None
    assert [(s.label, s.configurations) for s in read.value.steps] == [("b", ("debug", "release")), ("a", ())]
