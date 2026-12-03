from csorchestrator.application import presentation
from csorchestrator.application.presentation import Tone
from csorchestrator.application.view_model import LastOutcome, RunPhase, RunView, StepRow, StepStatus
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import PlanCode, Reused, Selected, Skipped, SkipReason
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Action
from csorchestrator.engine.history import StepOutcome

KEY = StepKey("build", PerVariant(Variant("debug")))


def _row(**changes: object) -> StepRow:
    row = StepRow(key=KEY, title="Build it", tags=frozenset({"libs"}), extras=())
    return StepRow(**{**row.__dict__, **changes})


def test_marks_and_lines() -> None:
    assert [presentation.decision_mark(d) for d in (None, Selected(()), Skipped(SkipReason.STOPPED), Reused(KEY))] == [
        " ",
        "+",
        "-",
        "=",
    ]
    assert presentation.row_line(_row()) == "    build [debug]"
    running = _row(decision=Selected(()), status=StepStatus.RUNNING, action="build")
    assert presentation.row_line(running) == "+ ▶ build [debug]  running (build)"
    assert presentation.row_line(running, short=True) == "+ ▶ variant debug  running (build)"
    done = _row(status=StepStatus.SUCCESS, duration_s=1.25)
    assert presentation.row_line(done) == "  ✔ build [debug]  success  1.2s"
    assert presentation.tone(done) is Tone.GOOD and presentation.tone(_row()) is Tone.MUTED
    last = _row(last=LastOutcome(outcome=StepOutcome.FAILED, run_id="r1", action="run"))
    assert presentation.status_text(last) == "last: failed"


def test_details() -> None:
    error = Diagnostic.error(PlanCode.STEP_ID_INVALID, "broken", hint="fix it")
    row = _row(
        decision=Skipped(SkipReason.EARLIER_FAILURE),
        status=StepStatus.SKIPPED,
        skip_reason=SkipReason.EARLIER_FAILURE,
        diagnostics=(error,),
        log_dropped=3,
        last=LastOutcome(outcome=StepOutcome.SUCCESS, run_id="r1", action="run"),
    )
    assert presentation.step_details(row) == [
        "build [debug]: Build it",
        "plan: an earlier step failed",
        "status: skipped (an earlier step failed)",
        "last run: success, run r1",
        "tags: libs",
        "log: the first 3 line(s) are only in the run folder",
        "error: broken [step.id.invalid]",
        "  hint: fix it",
    ]
    reused = _row(status=StepStatus.REUSED, reused_by=StepKey("shell"), duration_s=None)
    assert "status: reused (done by shell)" in presentation.step_details(reused)
    assert presentation.has_errors((error,)) and not presentation.has_errors(())


def test_actions_and_the_run() -> None:
    clean = Action(name="clean", effects=frozenset({Effect.DESTRUCTIVE}))
    assert presentation.action_label(clean) == "clean ⚠" and presentation.action_label(Action(name="nap")) == "nap"
    assert presentation.run_line(RunView()) == "no run yet: choose a profile, then run"
    notice = Diagnostic.error(PlanCode.RULE_CRASHED, "x")
    run = RunView(phase=RunPhase.FAILED, run_id="r2", profile="happy", duration_s=2.0, notices=(notice,))
    assert presentation.run_line(run) == "run r2  profile happy  failed  2.0s  1 notice(s)"
    assert presentation.run_line(RunView(phase=RunPhase.RUNNING, profile="all")) == "run …  profile all  running"
