import dataclasses
from pathlib import Path

from csorchestrator.application import presentation, view_model
from csorchestrator.application.checkouts import CheckoutView, NextRun, Origin, Setting, Source
from csorchestrator.application.presentation import Tone
from csorchestrator.application.view_model import (
    CheckoutRow,
    GroupNode,
    LastOutcome,
    RunPhase,
    RunView,
    RunViewModel,
    StepRow,
    StepStatus,
    TreeNode,
)
from csorchestrator.domain.checkout import CheckoutMode
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import PlanCode, Reused, Selected, Skipped, SkipReason
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Action, ActionRun
from csorchestrator.engine.run_record import StepOutcome
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE
from tests.application import shells

OWN = Path(Path.cwd().anchor, "me", "core")  # absolute on every platform (with a drive on Windows)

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


def test_what_the_plan_runs() -> None:
    """The runs column: actions and configurations, or why not; a step that runs is plain before the run."""
    build, install = Action(name="build", description=""), Action(name="install", description="")
    both = (DEBUG, RELEASE)
    same = _row(decision=Selected((ActionRun(build, both), ActionRun(install, both))))
    assert presentation.plan_text(same) == "build, install · debug, release"
    differ = _row(decision=Selected((ActionRun(build, both), ActionRun(install, (DEBUG,)))))
    assert presentation.plan_text(differ) == "build (debug, release), install (debug)"
    plain = _row(decision=Selected((ActionRun(build),)))
    assert presentation.plan_text(plain) == "build" and presentation.row_line(plain) == "+   build [debug]  build"
    skipped = _row(decision=Skipped(SkipReason.NOT_IN_PROFILE))
    assert presentation.plan_text(skipped) == "not in the profile" and presentation.plan_text(_row()) == ""
    assert presentation.plan_text(_row(decision=Reused(StepKey("other")))) == "done by 'other'"
    assert presentation.tone(plain) is Tone.NEUTRAL and presentation.tone(skipped) is Tone.MUTED
    group = GroupNode("build", (TreeNode("build", (KEY,)),))
    assert presentation.group_line(group, [plain, skipped]) == "build  2 steps · 1 run"
    assert presentation.variants_line(TreeNode("build", (KEY,)), [plain, skipped]) == "build  2 variants · 1 run"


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


def test_a_checkout_a_group_and_the_logs_of_several_steps() -> None:
    checkout = CheckoutRow(
        ref="main",
        mode=CheckoutMode.KEEP,
        chosen=CheckoutMode.KEEP,
        local_path=OWN,
        on_disk="detached",
        view=CheckoutView(
            settings=(Setting("ref", "main"), Setting("mode", "keep", Origin(Source.HERE, "chosen here"), "update")),
            on_disk="detached",
            next_run=NextRun("kept as it is, no network"),
        ),
    )
    core = StepRow(key=StepKey("core"), title="", tags=frozenset(), extras=(), checkout=checkout)
    assert presentation.step_details(core) == [
        "core",
        "ref: main",
        "mode: keep (chosen here; recipe: update)",
        "on disk: detached",
        "next run: kept as it is, no network",
    ]
    (section,) = presentation.step_sections(core)
    assert section.title == "checkout" and [f.tone for f in section.fields] == [
        Tone.NEUTRAL,
        Tone.CHANGED,
        Tone.NEUTRAL,
        Tone.GOOD,
    ]
    assert presentation.row_line(core) == "    core ◆"
    lie = StepRow(key=StepKey("lie"), title="", tags=frozenset(), extras=(), status=StepStatus.SUCCESS)
    lie = StepRow(**{**lie.__dict__, "checkout": dataclasses.replace(checkout, chosen=None)})
    group = GroupNode("checkout", (TreeNode("core", (core.key,)), TreeNode("lie", (lie.key,))))
    assert presentation.group_line(group, [core, lie]) == "checkout  2 steps  1 ✔  2 changed ◆"
    assert presentation.log_prefix(core, [core]) == "" and presentation.log_prefix(core, [core, lie]) == "[core] "
    release = _row(key=StepKey("build", PerVariant(Variant("release"))))
    assert presentation.log_prefix(release, [_row(), release]) == "[variant release] "


def test_the_providers_variants_taken(tmp_path: Path) -> None:
    """The picks are the provide steps' PICKED notes (one per inexact provider), each with its consumer's variant;
    a recipe without providers has none to show."""
    assert view_model.provider_picks(RunViewModel(shells.variants_session(tmp_path)).state()) is None
    state = RunViewModel(shells.providers_session(tmp_path / "p")).state()
    assert view_model.provider_picks(state) == ()
    assert presentation.providers_tab(()) == "Providers"
    state = shells.with_pick(state)
    picks = view_model.provider_picks(state)
    assert picks is not None and [p.key for p in picks] == [shells.PROVIDE_CLANG]
    assert presentation.providers_tab(picks) == "Providers [1]"
    variant = presentation.step_name(state.row(shells.PROVIDE_CLANG), short=True)
    assert presentation.pick_columns(picks[0], state) == (variant, shells.WHY, shells.TAKEN, "the recipe")
    assert presentation.pick_line(picks[0], state) == f"{variant}: {shells.WHY} · {shells.TAKEN} · from the recipe"
    hidden = dataclasses.replace(state, hidden=frozenset({shells.CLANG_HERE}))
    assert view_model.provider_picks(hidden) == ()  # its variant off: not drawn
