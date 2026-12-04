"""The problems panel's content: every problem in view, by group and step, filtered by level."""

import time
from pathlib import Path
from types import SimpleNamespace

from csorchestrator.application import presentation
from csorchestrator.application.presentation import Problem, ProblemSource
from csorchestrator.application.view_model import RunPhase, RunViewModel, Started
from csorchestrator.domain.diagnostic import Level
from tests.application.shells import ALPHA, BETA, checkout_session
from tests.application.test_view_model import FAIL, Ui

_NONE = SimpleNamespace(changed_on_disk=None)


def test_a_failed_run_and_its_steps(tmp_path: Path) -> None:
    ui = Ui(tmp_path)
    assert presentation.problems(ui.vm.state()) == []
    assert presentation.problem_counts([]) == "no problems"
    assert ui.finish(ui.vm.run("faults")) is RunPhase.FAILED
    state = ui.vm.state()
    found = presentation.problems(state)
    fail = [p for p in found if p.key == FAIL]
    assert [(p.level, p.source, p.code) for p in fail] == [(Level.ERROR, ProblemSource.RUN, "smoke.fail")]
    groups = presentation.problem_groups(state, found)
    assert any(s.key == FAIL for g in groups if g.title is None for s in g.steps)  # no group: at the top level
    assert presentation.problem_counts(found).startswith(f"{sum(p.level is Level.ERROR for p in found)} error")


def test_what_the_next_run_of_a_checkout_will_do(tmp_path: Path) -> None:
    vm = RunViewModel(checkout_session(tmp_path)[0])
    assert isinstance(vm.run("all"), Started) and vm.wait(30)
    (vm._session.workspace / "src" / "beta" / "STATUS.txt").write_text("mine", encoding="utf-8")
    vm.refresh_checkouts()
    state = vm.state()
    by_source = {p.source: p for p in presentation.problems(state) if p.key == BETA}
    changed, beta = by_source[ProblemSource.DISK], by_source[ProblemSource.NEXT_RUN]
    assert (changed.level, changed.source) == (Level.INFO, ProblemSource.DISK)
    assert changed.message.startswith("changed since the last run: was branch dev @ ")
    assert changed.message.endswith(", no modified files")
    assert beta == Problem(
        Level.ERROR,
        ProblemSource.NEXT_RUN,
        "next run: fails: 1 modified file (keep builds them, reset drops them)",
        BETA,
    )
    (group,) = presentation.problem_groups(state, [beta])
    assert group.title == "checkout" and [s.label for s in group.steps] == ["beta"]
    warning = Problem(Level.WARNING, ProblemSource.RUN, "slow")
    assert presentation.at_least([beta, warning], Level.ERROR) == [beta]
    assert presentation.problem_counts([beta, warning]) == "1 error, 1 warning"


def test_read_again_in_the_background(tmp_path: Path) -> None:
    vm = RunViewModel(checkout_session(tmp_path)[0])
    assert isinstance(vm.run("all"), Started) and vm.wait(30)
    alpha = vm._session.workspace / "src" / "alpha"
    (alpha / "new.txt").write_text("mine", encoding="utf-8")
    vm.refresh_checkouts(background=True)
    deadline = time.monotonic() + 10
    while (vm.state().row(ALPHA).checkout or _NONE).changed_on_disk is None:
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)
    row = vm.state().row(ALPHA)
    assert row.checkout is not None and row.checkout.on_disk.endswith("1 modified file")
    (on_disk,) = [line for line in presentation.step_details(row) if line.startswith("on disk: ")]
    assert "1 modified file (since the last run: was branch main @ " in on_disk
    assert on_disk.endswith(", no modified files)")
