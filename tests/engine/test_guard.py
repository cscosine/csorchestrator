from pathlib import Path

from csorchestrator.domain.events import RunStarted, StepOutput
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Plan
from csorchestrator.domain.profile import ALL
from csorchestrator.engine.guard import EngineCode, internal_error, write_bug_report


def test_bug_report_has_what_a_maintainer_needs(tmp_path: Path) -> None:
    recent = (
        RunStarted(run_id="r", plan=Plan(profile=ALL, entries=())),
        StepOutput(run_id="r", step=StepKey("s"), line="x"),
    )
    path = write_bug_report(tmp_path, "the 'run' action of 'a'", RuntimeError("boom"), "Traceback ...", recent).value
    assert path is not None and path.parent == tmp_path / ".csorchestrator" / "bug-reports"
    text = path.read_text(encoding="utf-8")
    for expected in [
        "where: the 'run' action of 'a'",
        "error: RuntimeError: boom",
        "csorchestrator:",
        "python:",
        "host:",
        "Traceback ...",
        "RunStarted(run_id='r', profile='all')",
        '"line": "x"',
    ]:
        assert expected in text


def test_bug_report_that_cannot_be_written(tmp_path: Path) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    report = write_bug_report(blocked, "x", RuntimeError("e"), "", ())
    assert [d.code for d in report.errors] == [EngineCode.BUG_REPORT_UNWRITTEN]
    diagnostic = internal_error("x", RuntimeError("e"), report)
    assert diagnostic.code is EngineCode.INTERNAL_ERROR
    assert diagnostic.hint is not None and diagnostic.hint.startswith("the bug report could not be written: ")
