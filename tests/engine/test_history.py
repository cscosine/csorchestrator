import json
from pathlib import Path

from csorchestrator.domain.diagnostic import Level
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.step import Step
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.executor import Executor
from csorchestrator.engine.history import HistoryCode, RunHistory
from csorchestrator.engine.run_record import RUNS, RunRecordSink, RunState, StepOutcome
from tests.engine.fakes import Checkout, Echo, Fail, backend


def _record(workspace: Path, steps: list[Step]) -> str:
    plan = make_plan(steps, ALL).value
    assert plan is not None
    record = RunRecordSink(workspace)
    bus = EventBus()
    bus.subscribe(record)
    Executor(plan=plan, backend=backend, bus=bus, workspace=workspace).run()
    assert record.folder is not None
    return record.folder.name


def _fake(workspace: Path, run_id: str) -> None:
    """A run folder with a minimal record: ids chosen by the test, to order them."""
    folder = workspace / RUNS / run_id
    folder.mkdir(parents=True)
    data = {"run_id": run_id, "profile": "all", "started": "t", "state": "success", "steps": []}
    (folder / "record.json").write_text(json.dumps(data), encoding="utf-8")


def test_a_run_read_back(tmp_path: Path) -> None:
    steps: list[Step] = [
        Checkout(id="c1", repo="r", folder="f"),
        Checkout(id="c2", repo="r", folder="f"),
        Fail(id="b"),
        Echo(id="after"),
    ]
    run_id = _record(tmp_path, steps)
    found = RunHistory(tmp_path).find(None)
    run = found.value
    assert run is not None and run.run_id == run_id and run.state is RunState.FAILED and run.duration_s is not None
    assert [(s.number, s.action_number, s.outcome) for s in run.steps] == [
        (1, 1, StepOutcome.SUCCESS),
        (2, None, StepOutcome.REUSED),
        (3, 1, StepOutcome.FAILED),
        (4, None, StepOutcome.SKIPPED),
    ]
    clone, reused, failed, skipped = run.steps
    assert clone.step_id == "c1" and clone.variant is None and run.project is None and run.version is None
    assert clone.log is not None and clone.log.read_text(encoding="utf-8") == "cloning r\n"
    assert reused.by == "c1" and skipped.reason == "earlier-failure" and failed.log is None
    assert [(d.level, d.code) for d in failed.diagnostics] == [(Level.ERROR, "fake.fail")]


def test_find_by_a_unique_start_of_the_id(tmp_path: Path) -> None:
    history = RunHistory(tmp_path)
    assert [d.code for d in history.find(None).diagnostics] == [HistoryCode.NO_RUNS]
    for run_id in ("20260101-aa", "20260102-ab", "20260103-b"):
        _fake(tmp_path, run_id)
    last = history.find(None).value
    assert last is not None and last.run_id == "20260103-b"
    assert history.find("20260102").value is not None
    assert [d.code for d in history.find("2026010").diagnostics] == [HistoryCode.RUN_AMBIGUOUS]
    assert [d.code for d in history.find("2027").diagnostics] == [HistoryCode.RUN_UNKNOWN]


def test_an_unreadable_record_is_a_warning_in_the_list(tmp_path: Path) -> None:
    _fake(tmp_path, "1")
    (tmp_path / RUNS / "2").mkdir()  # a crash before the first write, or a folder of someone else
    (tmp_path / RUNS / "stray.txt").write_text("x")
    listed = RunHistory(tmp_path).runs()
    assert listed.value is not None and [r.run_id for r in listed.value] == ["1"]
    assert [(d.level, d.code) for d in listed.diagnostics] == [(Level.WARNING, HistoryCode.RECORD_UNREADABLE)]
    assert [d.code for d in RunHistory(tmp_path).find("2").diagnostics] == [HistoryCode.RECORD_UNREADABLE]


def test_prune_and_clean(tmp_path: Path) -> None:
    history = RunHistory(tmp_path)
    assert history.clean() == 0  # no runs folder yet
    for i in range(5):
        _fake(tmp_path, f"run{i}")
    assert history.prune(keep=2) == 3
    assert [r.run_id for r in history.runs().value or ()] == ["run4", "run3"]
    assert history.clean() == 2 and history.runs().value == ()
