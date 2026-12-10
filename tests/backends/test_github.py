from dataclasses import dataclass
from pathlib import Path

from csorchestrator.backends.backend import RunInfo
from csorchestrator.backends.github import Fragment, GitHubBackend, GitHubContext, GitHubRun
from csorchestrator.domain.claims import ClaimTable
from csorchestrator.domain.events import RunEvent, RunFinished, Status, StepFinished
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Step
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.executor import Executor
from csorchestrator.engine.guard import EngineCode
from csorchestrator.foundation.cancel import CancellationToken


@dataclass(frozen=True, kw_only=True)
class Hello(Step):
    who: str


class _Keep(GitHubBackend):
    """Keeps its run, to read the fragments after it."""

    kept: GitHubRun | None = None

    def begin(self, info: RunInfo) -> GitHubRun:
        self.kept = super().begin(info)
        return self.kept


def _run(tmp_path: Path, backend: GitHubBackend, steps: list[Step]) -> list[RunEvent]:
    plan = make_plan(steps, ALL).value
    assert plan is not None
    events: list[RunEvent] = []
    bus = EventBus()
    bus.subscribe(events.append)
    Executor(plan=plan, backend=backend, bus=bus, workspace=tmp_path).run()
    return events


def test_each_action_adds_its_fragment_in_the_order_of_the_plan(tmp_path: Path) -> None:
    backend = _Keep()

    @backend.handles(Hello)
    def _hello(step: Hello, context: GitHubContext) -> Result[None]:
        context.add({"name": f"hello {step.who}", "run": f"echo {step.who}"})
        return Result.success(None)

    events = _run(tmp_path, backend, [Hello(id="a", who="you"), Hello(id="b", who="me")])
    assert isinstance(events[-1], RunFinished) and events[-1].status is Status.SUCCESS
    assert backend.kept is not None and backend.kept.fragments == [
        Fragment(step=StepKey("a"), action="run", workflow_steps=({"name": "hello you", "run": "echo you"},)),
        Fragment(step=StepKey("b"), action="run", workflow_steps=({"name": "hello me", "run": "echo me"},)),
    ]


def test_a_fault_in_a_github_handler_is_a_report_not_a_crash(tmp_path: Path) -> None:
    backend = GitHubBackend()

    @backend.handles(Hello)
    def _hello(step: Hello, context: GitHubContext) -> Result[None]:
        raise RuntimeError("a bug in a fragment")

    events = _run(tmp_path, backend, [Hello(id="a", who="you")])
    finished = next(e for e in events if isinstance(e, StepFinished))
    assert finished.status is Status.FAILED
    (diagnostic,) = finished.diagnostics
    assert diagnostic.code is EngineCode.INTERNAL_ERROR and "a bug in a fragment" in diagnostic.message
    assert diagnostic.hint is not None and Path(diagnostic.hint.removeprefix("bug report: ")).is_file()


def test_the_fragments_in_the_order_of_the_plan_whatever_order_they_came_in(tmp_path: Path) -> None:
    """Steps independent of each other run at the same time and finish in any order: the workflow keeps the plan's."""
    plan = make_plan([Hello(id="a", who="you"), Hello(id="b", who="me")], ALL).value
    assert plan is not None
    info = RunInfo(
        run_id="r",
        plan=plan,
        workspace=tmp_path,
        token=CancellationToken(),
        publish=lambda event: None,
        claims=ClaimTable(),
    )
    run = GitHubRun(info)
    for step in reversed(plan.entries):
        run.add(Fragment(step=step.step.key, action="run", workflow_steps=()))
    assert [f.step for f in run.fragments] == [StepKey("a"), StepKey("b")]
