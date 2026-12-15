"""A run as Markdown."""

from pathlib import Path

import pytest

from csorchestrator.application.report import OUTPUT_LINES, duration, markdown
from csorchestrator.domain.diagnostic import Level
from csorchestrator.engine.history import RecordedDiagnostic, RecordedRun, RecordedStep
from csorchestrator.engine.run_record import RunState, StepOutcome


def _step(step_id: str, outcome: StepOutcome, variant: str | None = None, **more: object) -> RecordedStep:
    values: dict[str, object] = {
        "number": 1,
        "action_number": 1,
        "action": "build",
        "duration_s": 2.0,
        "reason": None,
        "by": None,
        "diagnostics": (),
        "log": None,
    }
    label = f"{step_id} [{variant}]" if variant else step_id
    return RecordedStep(step_id=step_id, variant=variant, label=label, outcome=outcome, **(values | more))  # type: ignore[arg-type]


def _run(state: RunState, *steps: RecordedStep, **more: object) -> RecordedRun:
    values: dict[str, object] = {
        "project": "app",
        "version": "1.2.0",
        "profile": "all",
        "started": "2026-12-15T10:00:00+00:00",
        "duration_s": 192.0,
        "notices": (),
        "diagnostics": (),
    }
    return RecordedRun(run_id="r1", folder=Path("runs/r1"), state=state, steps=steps, **(values | more))  # type: ignore[arg-type]


def _said(level: Level, message: str, hint: str | None = None) -> RecordedDiagnostic:
    return RecordedDiagnostic(level=level, code="x.y", message=message, hint=hint)


def test_a_run_that_succeeded() -> None:
    skipped = {"action": None, "action_number": None, "duration_s": None}
    report = markdown(
        _run(
            RunState.SUCCESS,
            _step("repo/a", StepOutcome.SUCCESS, action="update"),
            _step("build/a", StepOutcome.SUCCESS, "gcc", configurations=("debug", "release")),
            _step("repo/b", StepOutcome.REUSED, **(skipped | {"by": "repo/a"})),
            _step("build/a", StepOutcome.SKIPPED, "clang", **(skipped | {"reason": "not-in-profile"})),
            _step("build/b", StepOutcome.SKIPPED, "clang", **(skipped | {"reason": "not-in-profile"})),
        )
    )
    assert report == (
        "# app 1.2.0: succeeded\n\n"
        "- Profile: `all`\n- Started: 2026-12-15T10:00:00+00:00\n- Duration: 3 min 12 s\n- Run: `r1`\n\n"
        "## Steps\n\n"
        "| Step | Variant | Action | Result | Duration |\n|---|---|---|---|---:|\n"
        "| repo/a |  | update | success | 2.0 s |\n"
        "| build/a | gcc | build: debug, release | success | 2.0 s |\n"
        "| repo/b |  |  | done by repo/a | - |\n\n"
        "Not run: 2 not-in-profile.\n"
    )


def test_what_failed_comes_first(tmp_path: Path) -> None:
    log = tmp_path / "a.log"
    log.write_text("".join(f"line {i}\n" for i in range(40)) + "\x1b[31merror\x1b[0m ```\n", encoding="utf-8")
    failed = _step(
        "build/a", StepOutcome.FAILED, "gcc", log=log, diagnostics=(_said(Level.ERROR, "it <broke>", "do\nthis"),)
    )
    warned = _step("repo/a", StepOutcome.SUCCESS, diagnostics=(_said(Level.WARNING, "old"), _said(Level.INFO, "fine")))
    run = _run(
        RunState.FAILED,
        warned,
        failed,
        diagnostics=(_said(Level.ERROR, "the run"),),
        notices=(_said(Level.WARNING, "a sink"),),
    )
    report = markdown(run)
    assert report.startswith("# app 1.2.0: failed\n")
    assert report.index("## Failures") < report.index("## Warnings") < report.index("## Steps")
    assert "- error: the run (`x.y`)\n\n### build/a [gcc]: failed\n\nAction build, after 2.0 s." in report
    assert "- error: it \\<broke> (`x.y`)\n  - hint: do this\n" in report
    assert f"The last {OUTPUT_LINES} of 41 lines of its output:\n\n````text\nline 11\n" in report
    assert "\nline 39\nerror ```\n````\n" in report  # the colours dropped, the fence longer than what it holds
    assert "## Warnings\n\n- a sink (`x.y`)\n- repo/a: old (`x.y`)\n\n" in report and "fine" not in report


def test_the_output_not_there(tmp_path: Path) -> None:
    empty = tmp_path / "empty.log"
    empty.touch()
    gone = markdown(_run(RunState.INTERRUPTED, _step("a", StepOutcome.INTERRUPTED, log=tmp_path / "gone.log")))
    assert "# app 1.2.0: interrupted" in gone and "### a: interrupted" in gone and "Its output cannot be read: " in gone
    assert "output" not in markdown(_run(RunState.FAILED, _step("a", StepOutcome.FAILED, log=empty)))


def test_a_run_not_finished_of_an_older_record() -> None:
    report = markdown(_run(RunState.RUNNING, project=None, version=None, duration_s=None))
    assert report.startswith("# run: not finished\n") and "- Duration: -\n" in report
    assert report.endswith("## Steps\n\nNone.\n")


def test_the_markup_of_a_text() -> None:
    said = _said(Level.ERROR, "third_party_libs: __init__, *all*, C:\\x, `y`, see [a](b)")
    report = markdown(_run(RunState.FAILED, diagnostics=(said,)))
    assert "third_party_libs: \\_\\_init\\_\\_, \\*all\\*, C:\\\\x, \\`y\\`, see [a\\](b)" in report


def test_a_cell_keeps_the_table() -> None:
    assert "| a\\|b |  | build |" in markdown(_run(RunState.SUCCESS, _step("a|b", StepOutcome.SUCCESS)))


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(None, "-"), (4.21, "4.2 s"), (59.97, "1 min 00 s"), (192.4, "3 min 12 s"), (3840, "1 h 04 min")],
)
def test_durations(seconds: float | None, text: str) -> None:
    assert duration(seconds) == text
