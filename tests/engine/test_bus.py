import threading

from csorchestrator.domain.events import RunEvent, StepOutput
from csorchestrator.domain.key import StepKey
from csorchestrator.engine.bus import EventBus


def _event(i: int) -> StepOutput:
    return StepOutput(run_id="r", step=StepKey("s"), line=str(i))


def test_every_sink_gets_every_event_in_order() -> None:
    bus = EventBus()
    a: list[RunEvent] = []
    b: list[RunEvent] = []
    bus.subscribe(a.append)
    unsubscribe = bus.subscribe(b.append)
    bus.publish(_event(1))
    unsubscribe()
    bus.publish(_event(2))
    assert a == [_event(1), _event(2)] and b == [_event(1)]


def test_a_failing_sink_is_dropped_and_recorded_the_others_go_on() -> None:
    bus = EventBus()
    good: list[RunEvent] = []

    def bad(event: RunEvent) -> None:
        raise ValueError("sink broke")

    bus.subscribe(bad)
    bus.subscribe(good.append)
    bus.publish(_event(1))
    bus.publish(_event(2))
    assert good == [_event(1), _event(2)]
    failures = bus.take_failures()
    assert [(f.sink.endswith("bad"), type(f.error)) for f in failures] == [(True, ValueError)]
    assert "sink broke" in failures[0].traceback
    assert bus.take_failures() == []


def test_history_keeps_the_last_events() -> None:
    bus = EventBus(history=2)
    for i in range(3):
        bus.publish(_event(i))
    assert bus.recent == (_event(1), _event(2))


def test_publish_from_many_threads() -> None:
    bus = EventBus()
    seen: list[RunEvent] = []
    bus.subscribe(seen.append)

    def publish_many() -> None:
        for i in range(100):
            bus.publish(_event(i))

    threads = [threading.Thread(target=publish_many) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(seen) == 400
