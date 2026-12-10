"""Run a command: its output line by line as it comes, stoppable with its whole process tree.

The command runs in its own process group (POSIX: a new session; Windows: a new process group), so a stop reaches
the processes it started too: POSIX kills the group, Windows kills the tree (``taskkill /T /F``).
"""

import contextlib
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.stream import Stream

OnLine = Callable[[str, Stream], None]  # (a line without its end of line, the stream it came from)


@dataclass(frozen=True)
class Exited:
    """The command ended by itself."""

    code: int

    @property
    def succeeded(self) -> bool:
        return self.code == 0


@dataclass(frozen=True)
class Stopped:
    """Stopped on request: killed with its tree, or never started because the stop came first."""

    @property
    def succeeded(self) -> bool:
        return False


ProcessOutcome = Exited | Stopped


def _kill_tree(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    if sys.platform == "win32":  # pragma: no cover - Windows only
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
    else:
        with contextlib.suppress(ProcessLookupError):  # already gone between poll() and killpg()
            os.killpg(process.pid, signal.SIGKILL)


def _pump(pipe: IO[str], stream: Stream, on_line: OnLine) -> None:
    for line in pipe:
        on_line(line.rstrip("\r\n"), stream)
    pipe.close()


def run_process(
    command: Sequence[str],
    on_line: OnLine,
    token: CancellationToken,
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> ProcessOutcome:
    """Run ``command`` (no shell), call ``on_line`` for every line of stdout and stderr, until it ends or ``token``
    is cancelled. Raises ``OSError`` when the command cannot be started (a missing executable): the caller decides.

    ``on_line`` is called from two reader threads: it must be thread-safe (the event bus is).
    """
    if token.cancelled:
        return Stopped()
    if sys.platform == "win32":  # pragma: no cover - Windows only
        group: dict[str, object] = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        group = {"start_new_session": True}
    process = subprocess.Popen(
        list(command),
        cwd=cwd,
        env=dict(env) if env is not None else None,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        **group,  # type: ignore[call-overload]
    )
    assert process.stdout is not None and process.stderr is not None
    readers = [
        threading.Thread(target=_pump, args=(process.stdout, Stream.STDOUT, on_line), daemon=True),
        threading.Thread(target=_pump, args=(process.stderr, Stream.STDERR, on_line), daemon=True),
    ]
    for reader in readers:
        reader.start()
    unregister = token.on_cancel(lambda: _kill_tree(process))
    try:
        exit_code = process.wait()
    finally:
        unregister()
    for reader in readers:
        reader.join()
    return Stopped() if token.cancelled else Exited(exit_code)


def start_detached(command: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None) -> None:
    """Start a program that lives on its own (a terminal, an editor): not waited for, no stdin or output of ours,
    out of our process group (it outlives csorchestrator). ``OSError``: it could not be started."""
    options: dict[str, object] = {}
    if sys.platform == "win32":
        options["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    else:
        options["start_new_session"] = True
    subprocess.Popen(  # noqa: S603 - a command of ours, from toolbox.opener
        list(command),
        cwd=cwd,
        env=None if env is None else dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **options,  # type: ignore[call-overload]
    )
