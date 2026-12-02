from csorchestrator.foundation.cancel import CancellationToken


def test_callbacks_run_once_at_cancel() -> None:
    token = CancellationToken()
    calls: list[str] = []
    token.on_cancel(lambda: calls.append("a"))
    unregister = token.on_cancel(lambda: calls.append("b"))
    unregister()
    assert not token.cancelled
    token.cancel()
    token.cancel()
    assert token.cancelled and calls == ["a"]


def test_a_callback_registered_after_cancel_runs_at_once() -> None:
    token = CancellationToken()
    token.cancel()
    calls: list[int] = []
    unregister = token.on_cancel(lambda: calls.append(1))
    unregister()
    assert calls == [1]
    assert token.sleep(0.0)


def test_sleep_runs_out_when_not_cancelled() -> None:
    assert not CancellationToken().sleep(0.01)
