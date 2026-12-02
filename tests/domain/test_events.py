from csorchestrator.domain.events import RunFinished, RunStarted, Status, StepFinished, StepOutput, Stream
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Plan
from csorchestrator.domain.profile import ALL


def test_events_carry_the_run_id() -> None:
    plan = Plan(profile=ALL, entries=())
    events = [
        RunStarted(run_id="r1", plan=plan),
        StepOutput(run_id="r1", step=StepKey("a"), line="hello", stream=Stream.STDERR),
        StepFinished(run_id="r1", step=StepKey("a"), action="run", status=Status.SUCCESS, duration_s=0.1),
        RunFinished(run_id="r1", status=Status.INTERRUPTED, duration_s=0.2),
    ]
    assert {e.run_id for e in events} == {"r1"}
    assert StepOutput(run_id="r", step=StepKey("a"), line="x").stream is Stream.STDOUT
