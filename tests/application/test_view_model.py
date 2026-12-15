import json
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from csorchestrator.api.recipe import Recipe
from csorchestrator.application import view_model
from csorchestrator.application.session import Session
from csorchestrator.application.view_model import (
    Confirm,
    Done,
    GroupNode,
    LogLine,
    Refused,
    Request,
    RunPhase,
    RunViewModel,
    Shown,
    Started,
    StepStatus,
    TreeNode,
    ViewCode,
)
from csorchestrator.domain.events import RunEvent, StepOutput, Stream
from csorchestrator.domain.host import HostPlatform, OffByDefault, Unrunnable
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Plan, Reused, Selected, Skipped, SkipReason
from csorchestrator.domain.platform import Architecture, ArchitectureVariant, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Step
from csorchestrator.engine.bus import Sink
from csorchestrator.engine.executor import RunningExecution
from csorchestrator.engine.run_record import RunRecordSink, StepOutcome
from csorchestrator.toolbox import cscmake
from tests.application import shells
from tests.smoke import smoke_recipe

SLEEP, SHELL, LONG = StepKey("sleep"), StepKey("shell"), StepKey("long-output")
DEBUG = StepKey("build", PerVariant(Variant("debug")))
FAIL, RAISE = StepKey("fault/fail"), StepKey("fault/raise")


class Ui:
    """A UI without a display: counts the wakes, takes the changes when asked."""

    def __init__(self, tmp_path: Path, wake: Callable[[], None] | None = None) -> None:
        self.workspace = tmp_path / "workspace"
        project = tmp_path / "project"
        project.mkdir()
        session = Session.open(smoke_recipe.create_recipe(), project, self.workspace).value
        assert session is not None
        self.wakes = 0
        self.vm = RunViewModel(session, wake=wake or self._wake)

    def _wake(self) -> None:
        self.wakes += 1

    def finish(self, request: Request) -> RunPhase:
        assert isinstance(request, Started), request
        assert self.vm.wait(20)
        return self.vm.state().run.phase

    def until(self, condition: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 10
        while not condition():
            assert time.monotonic() < deadline, "timed out"
            time.sleep(0.01)


@pytest.fixture
def ui(tmp_path: Path) -> Ui:
    return Ui(tmp_path)


def _codes(diagnostics: tuple[Shown, ...]) -> list[str]:
    return [str(d.code) for d in diagnostics]


def test_before_any_run(ui: Ui) -> None:
    state = ui.vm.state()
    assert state.run.phase is RunPhase.IDLE and not ui.vm.running and ui.vm.wait(0)
    *steps, checkouts, builds = state.tree
    assert [(n.step_id, len(n.keys)) for n in steps if isinstance(n, TreeNode)] == [
        ("sleep", 1),
        ("shell", 1),
        ("long-output", 1),
        ("build", 2),
        ("fault/fail", 1),
        ("fault/raise", 1),
        ("remotes", 1),
        ("cases", 1),
        ("projects", 1),
    ]
    assert isinstance(checkouts, GroupNode) and checkouts.group == "checkout"
    cases = ("main", "tag", "dev", "dirty-keep", "feature-keep", "dirty-update", "feature-update")
    assert [n.step_id for n in checkouts.nodes] == [*(f"repo/{case}" for case in cases), "csCMake", *smoke_recipe.CHAIN]
    assert isinstance(builds, GroupNode) and builds.group == "build"  # the recipe lists them after the checkouts
    assert [n.step_id for n in builds.nodes] == [f"build/{name}" for name in smoke_recipe.CHAIN]
    row = state.row(SHELL)
    assert row.label == "shell" and row.title == "Write a file" and [a.name for a in row.extras] == ["clean"]
    assert row.status is None and row.decision is None and row.last is None
    assert state.row(DEBUG).label == "build [debug]"
    assert [a.profile.name for a in state.profiles] == [
        "all",
        "happy",
        "faults",
        "checkout",
        "checkout-faults",
        "builds",
        "build-all-debug",
    ]
    assert ui.vm.take_changes().empty and ui.wakes == 0
    ui.vm.stop()  # no run: nothing to do
    assert ui.vm.state().run.phase is RunPhase.IDLE


def test_preview_a_profile(ui: Ui) -> None:
    assert ui.vm.preview("faults") == Done("profile faults: 2 step(s) would run")
    state = ui.vm.state()
    assert isinstance(state.row(FAIL).decision, Selected)
    assert state.row(SLEEP).decision == Skipped(SkipReason.NOT_IN_PROFILE)
    assert state.row(FAIL).status is None  # a preview runs nothing
    assert ui.wakes == 1 and ui.vm.take_changes().everything
    refused = ui.vm.preview("nope")
    assert isinstance(refused, Refused) and _codes(refused.diagnostics) == ["profile.unknown"]


def test_the_selection_follows_the_run_until_one_is_chosen(ui: Ui) -> None:
    state = ui.vm.state()
    assert state.selected == (SLEEP,) and state.follow  # the first step, from the start
    ui.vm.select(StepKey("nope"))  # not a step: nothing changes
    assert ui.vm.state().selected == (SLEEP,) and ui.vm.state().follow
    ui.vm.select(SHELL)
    assert ui.vm.state().selected == (SHELL,) and not ui.vm.state().follow
    assert ui.vm.take_changes().empty  # the user's choice: the UI draws it at once

    release = StepKey("build", PerVariant(Variant("release")))
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS  # a run is followed again
    assert ui.vm.state().follow and ui.vm.state().selected == (release,)  # the last step that started
    assert ui.vm.take_changes().selection

    ui.vm.select(DEBUG, release)  # the variants of a step id
    ui.vm.set_follow(True)  # nothing running: the selection stays
    assert ui.vm.state().selected == (DEBUG, release) and ui.vm.state().follow
    ui.vm.set_follow(False)
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS
    ui.vm.select(SLEEP)
    ui.vm.view(ui.vm.state().runs[0].run_id)  # a past run shown: the live run is not followed
    ui.vm.set_follow(True)
    assert ui.vm.state().selected == (SLEEP,)


def test_a_happy_run(ui: Ui) -> None:
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS
    assert ui.wakes == 1  # 2000 lines and many steps: one wake until the UI takes the changes
    changes = ui.vm.take_changes()
    assert changes.everything and changes.run and SHELL in changes.steps
    assert changes.started == (SLEEP, SHELL, LONG, DEBUG, StepKey("build", PerVariant(Variant("release"))))
    assert len(changes.lines[LONG]) == 2000 and changes.lines[LONG][0].text == "line 0"
    assert changes.lines[LONG][0].action == "run"
    assert ui.vm.take_changes().empty

    state = ui.vm.state()
    assert state.run.profile == "happy" and state.run.run_id is not None and state.run.duration_s is not None
    for key in (SLEEP, SHELL, LONG, DEBUG):
        row = state.row(key)
        assert row.status is StepStatus.SUCCESS and row.action == "run" and row.duration_s is not None
        assert row.last is not None and row.last.outcome is StepOutcome.SUCCESS
        assert row.last.run_id == state.run.run_id
    assert state.row(FAIL).status is StepStatus.SKIPPED and state.row(FAIL).skip_reason is SkipReason.NOT_IN_PROFILE
    assert state.row(FAIL).last is None
    assert len(ui.vm.log(LONG)) == 2000 and state.row(LONG).log_dropped == 0
    assert ui.vm.log(SHELL)[0].text.startswith("wrote ")


def test_faults_a_retry_and_the_last_outcomes(ui: Ui) -> None:
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS
    assert ui.finish(ui.vm.run("faults")) is RunPhase.FAILED
    state = ui.vm.state()
    assert state.row(FAIL).status is StepStatus.FAILED and _codes(state.row(FAIL).diagnostics) == ["smoke.fail"]
    assert state.row(RAISE).skip_reason is SkipReason.EARLIER_FAILURE
    # the last outcome skips the runs that did nothing with the step
    sleep, fail = state.row(SLEEP).last, state.row(FAIL).last
    assert sleep is not None and sleep.outcome is StepOutcome.SUCCESS
    assert fail is not None and fail.outcome is StepOutcome.FAILED

    assert ui.finish(ui.vm.retry(RAISE)) is RunPhase.FAILED  # a bug in a handler: a report, the UI goes on
    state = ui.vm.state()
    assert state.run.profile == "retry" and state.row(RAISE).status is StepStatus.FAILED
    assert _codes(state.row(RAISE).diagnostics) == ["internal.error"]
    assert state.row(FAIL).decision == Skipped(SkipReason.NOT_IN_PROFILE)
    assert list((ui.workspace / ".csorchestrator" / "bug-reports").iterdir())


def test_reused_steps(ui: Ui, monkeypatch: pytest.MonkeyPatch) -> None:
    key = StepKey("shell", PerVariant(Variant("debug")))
    recipe = smoke_recipe.create_recipe()
    twice = smoke_recipe.Shell(id="shell", text="smoke", scope=key.scope)
    session = Session.open(
        recipe.__class__(name="twice", steps=(*recipe.steps[:2], twice), extensions=recipe.extensions),
        ui.workspace.parent / "project",
        ui.workspace,
    ).value
    assert session is not None
    vm = RunViewModel(session)
    assert vm.preview("all") == Done("profile all: 2 step(s) would run")
    assert vm.state().row(key).decision == Reused(by=SHELL)
    assert isinstance(vm.run("all"), Started) and vm.wait(20)
    assert vm.state().row(key).status is StepStatus.REUSED and vm.state().row(key).reused_by == SHELL


def test_stop_a_run(ui: Ui) -> None:
    clean, extra = ui.vm.clean_history(), ui.vm.extra("clean", SHELL)  # answered too late, below
    assert isinstance(clean, Confirm) and isinstance(extra, Confirm)
    started = ui.vm.run("happy")
    assert isinstance(started, Started)
    ui.until(lambda: ui.vm.state().row(SLEEP).status is StepStatus.RUNNING)
    busy = ui.vm.run("happy")
    assert isinstance(busy, Refused) and _codes(busy.diagnostics) == [ViewCode.BUSY]
    assert isinstance(ui.vm.preview("all"), Refused) and isinstance(ui.vm.retry(SLEEP), Refused)
    assert isinstance(ui.vm.clean_history(), Refused)
    assert isinstance(clean.go(), Refused) and isinstance(extra.go(), Refused)  # another run started meanwhile
    ui.vm.stop()
    assert ui.vm.state().run.phase in (RunPhase.STOPPING, RunPhase.INTERRUPTED)
    assert ui.vm.wait(20)
    state = ui.vm.state()
    assert state.run.phase is RunPhase.INTERRUPTED and state.run.run_id == started.run_id
    assert state.row(SLEEP).status is StepStatus.INTERRUPTED
    assert state.row(SHELL).skip_reason is SkipReason.STOPPED


def test_a_stop_while_the_run_starts(ui: Ui, monkeypatch: pytest.MonkeyPatch) -> None:
    start = Session.start

    def start_then_stop(self: Session, plan: Plan, sinks: list[Sink], **named: object) -> RunningExecution:  # type: ignore[type-arg]
        running = start(self, plan, sinks, **named)  # type: ignore[arg-type]
        ui.vm.stop()  # the view-model has no handle on the run yet
        return running

    monkeypatch.setattr(Session, "start", start_then_stop)
    assert ui.finish(ui.vm.run("happy")) is RunPhase.INTERRUPTED


def test_extras(ui: Ui) -> None:
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS
    output = ui.workspace / smoke_recipe.OUTPUT
    assert output.is_file()

    asked = ui.vm.extra("clean", SHELL)
    assert isinstance(asked, Confirm) and asked.question == "destructive: shell (clean). Go on?"
    assert output.is_file()  # nothing runs before the answer
    assert ui.finish(asked.go()) is RunPhase.SUCCESS
    assert not output.exists() and ui.vm.state().row(SHELL).action == "clean"

    assert ui.finish(ui.vm.extra("nap", SLEEP)) is RunPhase.SUCCESS
    assert ui.vm.state().run.profile == "extra" and ui.vm.log(SLEEP)[0].action == "nap"
    unknown = ui.vm.extra("dance", SLEEP)
    assert isinstance(unknown, Refused) and _codes(unknown.diagnostics) == ["profile.action.unknown"]
    missing = ui.vm.retry(StepKey("nope"))
    assert isinstance(missing, Refused) and _codes(missing.diagnostics) == [ViewCode.STEP_UNKNOWN]
    nothing = ui.vm.retry()
    assert isinstance(nothing, Refused) and "no step nothing" in nothing.diagnostics[0].message


def test_retry_every_variant_of_a_step(ui: Ui) -> None:
    release = StepKey("build", PerVariant(Variant("release")))
    assert ui.finish(ui.vm.retry(DEBUG, release)) is RunPhase.SUCCESS
    state = ui.vm.state()
    assert state.row(DEBUG).status is StepStatus.SUCCESS and state.row(release).status is StepStatus.SUCCESS
    assert state.row(SHELL).decision == Skipped(SkipReason.NOT_IN_PROFILE)


def test_a_past_run_is_shown_read_only(ui: Ui) -> None:
    first = ui.vm.run("happy")
    assert ui.finish(first) is RunPhase.SUCCESS and isinstance(first, Started)
    assert ui.finish(ui.vm.run("faults")) is RunPhase.FAILED
    state = ui.vm.state()
    assert [r.run_id for r in state.runs][1] == first.run_id and not state.read_only
    ui.vm.take_changes()

    assert ui.vm.view(first.run_id) == Done(f"run {first.run_id}, read only")
    state = ui.vm.state()
    assert state.read_only and state.viewing == first.run_id and ui.vm.take_changes().everything
    assert state.run.phase is RunPhase.SUCCESS and state.run.profile == "happy" and state.run.run_id == first.run_id
    assert state.row(SHELL).status is StepStatus.SUCCESS and state.row(SHELL).duration_s is not None
    assert state.row(FAIL).status is StepStatus.SKIPPED and state.row(FAIL).skip_reason is SkipReason.NOT_IN_PROFILE
    assert state.row(SHELL).decision is None
    log = ui.vm.log(LONG)
    assert len(log) == 2000 and log[0] == LogLine(action="run", text="line 0")
    assert ui.vm.log(FAIL) == ()

    for refused in (
        ui.vm.run("happy"),
        ui.vm.retry(SHELL),
        ui.vm.extra("nap", SLEEP),
        ui.vm.preview("all"),
        ui.vm.clean_history(),
    ):
        assert isinstance(refused, Refused) and _codes(refused.diagnostics) == [ViewCode.READ_ONLY]

    assert ui.vm.view(None) == Done("the live run")
    state = ui.vm.state()
    assert not state.read_only and state.run.profile == "faults" and state.row(FAIL).status is StepStatus.FAILED
    unknown = ui.vm.view("nope")
    assert isinstance(unknown, Refused) and _codes(unknown.diagnostics) == ["history.run.unknown"]


def test_the_report_of_the_run_shown(ui: Ui, tmp_path: Path) -> None:
    none = ui.vm.save_report(tmp_path / "none.md")
    assert (
        not ui.vm.state().reportable and isinstance(none, Refused) and _codes(none.diagnostics) == ["view.report.none"]
    )
    first = ui.vm.run("faults")
    assert not ui.vm.state().reportable  # running
    assert ui.finish(first) is RunPhase.FAILED and isinstance(first, Started) and ui.vm.state().reportable
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS
    live = ui.vm.report().value
    assert live is not None and live.startswith("# smoke: succeeded\n") and "| build | debug | run |" in live
    ui.vm.view(first.run_id)
    file = tmp_path / "run.md"
    assert ui.vm.save_report(file) == Done(f"wrote {file}")
    assert file.read_text(encoding="utf-8").startswith("# smoke: failed\n")
    refused = ui.vm.save_report(tmp_path)  # a folder
    assert isinstance(refused, Refused) and _codes(refused.diagnostics) == ["view.report.not-written"]
    ui.vm.view(None)
    assert isinstance(ui.vm.clean_history(), Confirm)
    ui.workspace.joinpath(".csorchestrator", "runs").rename(tmp_path / "moved")
    assert _codes(ui.vm.report().diagnostics) == ["history.none"]


def test_a_past_run_keeps_the_live_one_going(ui: Ui) -> None:
    first = ui.vm.run("faults")
    assert ui.finish(first) is RunPhase.FAILED and isinstance(first, Started)
    assert isinstance(ui.vm.run("happy"), Started)
    ui.until(lambda: ui.vm.state().row(SLEEP).status is StepStatus.RUNNING)
    ui.vm.view(first.run_id)
    ui.vm.take_changes()
    assert ui.vm.wait(20)
    changes = ui.vm.take_changes()
    assert not changes.steps and not changes.lines  # the past run is shown: the live steps are not given
    assert ui.vm.state().run.run_id == first.run_id
    ui.vm.view(None)
    assert ui.vm.state().run.phase is RunPhase.SUCCESS and ui.vm.take_changes().everything


def test_a_past_run_from_another_recipe(ui: Ui) -> None:
    runs = ui.workspace / ".csorchestrator" / "runs" / "20990101T000000.000Z-abcdef"
    (runs / "logs").mkdir(parents=True)
    record = {
        "run_id": runs.name,
        "profile": "old",
        "started": "2099-01-01T00:00:00+00:00",
        "state": "running",
        "steps": [
            {"number": 1, "step": {"label": "gone"}, "status": "success"},
            {
                "number": 2,
                "action_number": 1,
                "step": {"label": "shell"},
                "status": "failed",
                "action": "run",
                "log": "logs/missing.log",
            },
            {"number": 3, "step": {"label": "sleep"}, "status": "reused", "by": {"label": "shell"}},
        ],
    }
    (runs / "record.json").write_text(json.dumps(record), encoding="utf-8")
    assert isinstance(ui.vm.view(runs.name), Done)
    state = ui.vm.state()
    assert state.run.phase is RunPhase.UNFINISHED and not state.run.phase.active
    assert _codes(state.run.diagnostics) == [ViewCode.STEP_NOT_IN_RECIPE] and "gone" in state.run.diagnostics[0].message
    assert state.row(SHELL).status is StepStatus.FAILED and state.row(SHELL).duration_s is None
    assert state.row(SLEEP).reused_by == SHELL
    (line,) = ui.vm.log(SHELL)
    assert line.stream is Stream.STDERR and "missing.log" in line.text


def test_clean_the_history(ui: Ui) -> None:
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS
    asked = ui.vm.clean_history()
    assert isinstance(asked, Confirm) and asked.question.startswith("delete every run in ")
    ui.vm.take_changes()
    assert asked.go() == Done("1 run(s) deleted")
    assert ui.vm.state().row(SLEEP).last is None and ui.vm.take_changes().everything


def test_an_unreadable_record_is_said(ui: Ui) -> None:
    broken = ui.workspace / ".csorchestrator" / "runs" / "20990101T000000.000Z-000000"
    broken.mkdir(parents=True)
    (broken / "record.json").write_text("{", encoding="utf-8")
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS
    assert _codes(ui.vm.state().history) == ["history.record.unreadable"]


def test_a_long_log_keeps_its_last_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(view_model, "LOG_LINES", 100)
    ui = Ui(tmp_path)
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS
    log = ui.vm.log(LONG)
    assert len(log) == 100 and log[-1].text == "line 1999" and ui.vm.state().row(LONG).log_dropped == 1900
    assert len(ui.vm.take_changes().lines[LONG]) == 100


def test_a_failing_output_is_a_notice(ui: Ui, monkeypatch: pytest.MonkeyPatch) -> None:
    record = RunRecordSink.__call__

    def broken(self: RunRecordSink, event: RunEvent) -> None:
        if isinstance(event, StepOutput):
            raise RuntimeError("record bug")
        record(self, event)

    monkeypatch.setattr(RunRecordSink, "__call__", broken)
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS
    state = ui.vm.state()
    assert _codes(state.run.notices) == ["internal.error"] and "record bug" in state.run.notices[0].message
    assert _codes(state.run.diagnostics) == ["internal.error"]


def test_a_bug_in_the_view_model_is_a_notice(ui: Ui, monkeypatch: pytest.MonkeyPatch) -> None:
    fold = RunViewModel._fold

    def broken(self: RunViewModel, event: RunEvent) -> None:
        if isinstance(event, StepOutput):
            raise RuntimeError("view-model bug")
        fold(self, event)

    monkeypatch.setattr(RunViewModel, "_fold", broken)
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS  # the run and the state go on
    notices = ui.vm.state().run.notices
    assert notices and all("view-model bug" in n.message for n in notices)
    assert "the view-model, on StepOutput" in notices[0].message


def test_a_failing_wake_is_dropped_and_said(tmp_path: Path) -> None:
    calls: list[int] = []

    def wake() -> None:
        calls.append(1)
        raise RuntimeError("ui bug")

    ui = Ui(tmp_path, wake=wake)
    assert ui.finish(ui.vm.run("happy")) is RunPhase.SUCCESS
    assert len(calls) == 1
    assert "the wake-up of the UI" in ui.vm.state().run.notices[0].message
    assert list((ui.workspace / ".csorchestrator" / "bug-reports").iterdir())


def test_a_bug_starting_a_run_is_refused(ui: Ui, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(self: Session, plan: Plan, sinks: list[Sink]) -> None:
        raise RuntimeError("start bug")

    monkeypatch.setattr(Session, "start", broken)
    refused = ui.vm.run("happy")
    assert isinstance(refused, Refused) and _codes(refused.diagnostics) == ["internal.error"]
    assert ui.vm.state().run.phase is RunPhase.FAILED and not ui.vm.running
    assert ui.vm.wait(0)


def test_the_tree_shows_the_steps_in_the_order_they_run(tmp_path: Path) -> None:
    steps = (Step(id="app", needs=("lib",)), Step(id="lib"), Step(id="other"))
    session = Session.open(Recipe(name="r", steps=steps), tmp_path, tmp_path / "w").value
    assert session is not None
    vm = RunViewModel(session)
    assert [n.keys for n in vm.state().tree] == [(StepKey("lib"),), (StepKey("app"),), (StepKey("other"),)]
    assert vm.state().selected == (StepKey("lib"),)  # the first to run


def test_the_variants_of_this_host(tmp_path: Path) -> None:
    """Every variant: on for those that run here, the others with why, each with its steps; off, a run skips its
    steps (the preview shows it)."""
    vm = RunViewModel(shells.variants_session(tmp_path), wake=lambda: None)
    view = vm.variants_view()
    assert view is not None and view.enabled
    assert [(r.variant, r.why, r.on) for r in view.rows] == [
        (shells.GCC_HERE, None, True),
        (shells.CLANG_HERE, None, True),
        (shells.ON_WINDOWS, Unrunnable.HOST, False),
    ]
    assert view.rows[2].keys == (StepKey("make", PerVariant(shells.ON_WINDOWS)),)
    assert isinstance(vm.preview("all"), Done)
    windows = StepKey("make", PerVariant(shells.ON_WINDOWS))
    clang = StepKey("make", PerVariant(shells.CLANG_HERE))
    assert vm.state().row(windows).decision == Skipped(SkipReason.NOT_HERE)
    assert isinstance(vm.set_variant(shells.CLANG_HERE, False), Done)  # the preview shown again
    assert vm.state().row(clang).decision == Skipped(SkipReason.NOT_CHOSEN)
    view = vm.variants_view()
    assert view is not None and [r.on for r in view.rows] == [True, False, False]
    assert vm.set_variant(shells.CLANG_HERE, True) is not None
    assert isinstance(vm.state().row(clang).decision, Selected)
    names = Recipe(name="names", steps=(Step(id="a", scope=PerVariant(Variant("debug"))),))
    only_names = Session.open(names, tmp_path, tmp_path / "names").value
    assert only_names is not None and RunViewModel(only_names, wake=lambda: None).variants_view() is None


def test_on_an_orin_a_generic_variant_is_off_until_turned_on(tmp_path: Path) -> None:
    """Generic and orin side by side (e.g. to compare them): the generic one runs here, off by default."""
    generic = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_22_04, Architecture.ARM64, Compiler.GCC, Generator.NINJA)
    orin = cscmake.orin_variants()[0]
    jetson = HostPlatform(
        host=Host.LINUX,
        os_version=OsVersion.UBUNTU_22_04,
        architecture=Architecture.ARM64,
        architecture_variant=ArchitectureVariant.ORIN,
        compilers=frozenset({Compiler.GCC}),
        generators=frozenset({Generator.NINJA}),
    )
    steps = tuple(Step(id="make", scope=PerVariant(v)) for v in (generic, orin))
    session = Session.open(Recipe(name="orin", steps=steps), tmp_path, tmp_path / "ws", host=jetson).value
    assert session is not None
    vm = RunViewModel(session, wake=lambda: None)
    view = vm.variants_view()
    assert view is not None
    assert [(r.why, r.on, r.runs_here) for r in view.rows] == [
        (OffByDefault.MORE_SPECIFIC, False, True),
        (None, True, True),
    ]
    key = StepKey("make", PerVariant(generic))
    assert isinstance(vm.preview("all"), Done) and not vm.state().in_view(key)
    assert vm.state().row(key).decision == Skipped(SkipReason.OFF_BY_DEFAULT)
    vm.set_variant(generic, True)
    assert vm.state().in_view(key) and isinstance(vm.state().row(key).decision, Selected)


def test_the_tree_draws_the_variants_that_are_on(tmp_path: Path) -> None:
    """The steps of a variant this host cannot run, or turned off, are not drawn; a selection of them moves."""
    vm = RunViewModel(shells.variants_session(tmp_path), wake=lambda: None)
    gcc, clang, windows = (
        StepKey("make", PerVariant(v)) for v in (shells.GCC_HERE, shells.CLANG_HERE, shells.ON_WINDOWS)
    )
    state = vm.state()
    assert [k for k in state.rows if state.shown(k)] == [gcc, clang] and not state.in_view(windows)
    vm.select(clang)
    vm.set_variant(shells.CLANG_HERE, False)
    state = vm.state()
    assert [k for k in state.rows if state.shown(k)] == [gcc] and state.selected == (gcc,)
