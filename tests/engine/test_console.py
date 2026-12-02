import io

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.events import (
    RunEvent,
    RunFinished,
    RunNotice,
    RunStarted,
    Status,
    StepFinished,
    StepOutput,
    StepReused,
    StepSkipped,
    StepStarted,
    Stream,
)
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Plan, SkipReason
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.engine.console import ConsoleSink
from csorchestrator.engine.guard import EngineCode
from tests.engine.fakes import FakeCode

LINUX = PerVariant(Variant("linux"))
MAC = PerVariant(Variant("mac"))


def test_console_lines() -> None:
    out, err = io.StringIO(), io.StringIO()
    sink = ConsoleSink(out, err)
    failure = Diagnostic.error(FakeCode.FAIL, "it broke", hint="try again")
    events: list[RunEvent] = [
        RunStarted(run_id="r", plan=Plan(profile=ALL, entries=())),
        StepStarted(run_id="r", step=StepKey("a"), action="run"),
        StepOutput(run_id="r", step=StepKey("a"), line="hello"),
        StepOutput(run_id="r", step=StepKey("a"), line="oops", stream=Stream.STDERR),
        StepFinished(
            run_id="r", step=StepKey("a"), action="run", status=Status.FAILED, duration_s=1.25, diagnostics=(failure,)
        ),
        StepSkipped(run_id="r", step=StepKey("b"), reason=SkipReason.EARLIER_FAILURE),
        StepReused(run_id="r", step=StepKey("c", MAC), by=StepKey("c", LINUX)),
        RunNotice(run_id="r", diagnostic=Diagnostic.error(EngineCode.INTERNAL_ERROR, "the output 'gui' failed")),
        RunFinished(run_id="r", status=Status.FAILED, duration_s=2.0),
    ]
    for event in events:
        sink(event)
    assert out.getvalue().splitlines() == [
        "run r: profile all, 0 step(s)",
        "> a (run)",
        "  | hello",
        "< a (run) failed (1.2s)",
        "  error: it broke [fake.fail]",
        "    hint: try again",
        "- b skipped: an earlier step failed",
        "= c [mac]: done by c [linux]",
        "run r: failed (2.0s)",
    ]
    assert err.getvalue() == "  | oops\n! error: the output 'gui' failed [internal.error]\n"
