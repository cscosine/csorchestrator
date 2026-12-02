import os
import sys
import threading
import time
from pathlib import Path

import pytest

from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.process import Exited, OnLine, Stopped, run_process
from csorchestrator.foundation.stream import Stream

PY = sys.executable


def _collect() -> tuple[list[tuple[str, Stream]], OnLine]:
    lines: list[tuple[str, Stream]] = []
    lock = threading.Lock()

    def on_line(line: str, stream: Stream) -> None:
        with lock:
            lines.append((line, stream))

    return lines, on_line


def test_both_streams_line_by_line_and_the_exit_code() -> None:
    lines, on_line = _collect()
    script = "import sys; print('out1'); print('err1', file=sys.stderr); print('out2'); sys.exit(3)"
    outcome = run_process([PY, "-c", script], on_line, CancellationToken())
    assert outcome == Exited(3) and not outcome.succeeded
    assert [line for line, stream in lines if stream is Stream.STDOUT] == ["out1", "out2"]
    assert [line for line, stream in lines if stream is Stream.STDERR] == ["err1"]


def test_success_and_cwd(tmp_path: Path) -> None:
    lines, on_line = _collect()
    outcome = run_process([PY, "-c", "import os; print(os.getcwd())"], on_line, CancellationToken(), cwd=tmp_path)
    assert outcome == Exited(0) and outcome.succeeded
    assert os.path.samefile(lines[0][0], str(tmp_path))


def test_a_missing_executable_raises_oserror() -> None:
    with pytest.raises(OSError):
        run_process(["csorchestrator-no-such-tool"], lambda line, stream: None, CancellationToken())


def test_an_already_cancelled_token_runs_nothing() -> None:
    token = CancellationToken()
    token.cancel()
    assert run_process([PY, "-c", "print(1)"], lambda line, stream: None, token) == Stopped()


def test_cancel_stops_a_long_command_quickly() -> None:
    token = CancellationToken()
    lines, on_line = _collect()
    script = "import time\nfor i in range(1000):\n    print(i, flush=True)\n    time.sleep(0.05)"
    threading.Timer(0.3, token.cancel).start()
    started = time.monotonic()
    outcome = run_process([PY, "-c", script], on_line, token)
    assert outcome == Stopped() and not outcome.succeeded
    assert time.monotonic() - started < 5
    assert lines  # it ran, and its output came while it ran


@pytest.mark.skipif(sys.platform == "win32", reason="process groups: POSIX check (Windows kills the tree)")
def test_cancel_kills_the_processes_it_started() -> None:
    token = CancellationToken()
    lines, on_line = _collect()
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(60)\n"
    )

    def cancel_when_child_known() -> None:
        while not lines:
            time.sleep(0.02)
        token.cancel()

    threading.Thread(target=cancel_when_child_known, daemon=True).start()
    run_process([PY, "-c", script], on_line, token)
    child = int(lines[0][0])
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    pytest.fail(f"the grandchild {child} survived the stop")
