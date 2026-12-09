"""The executor: runs a plan on the caller's thread or a worker thread (B18).

The same for every backend. Before anything runs, the backend's preflight (a handler for every selected step, what
only the backend can check). Consecutive steps of kinds declared concurrent (``Step.concurrent``), with no ``needs``
between them, run at the same time in a bounded pool; the others one action at a time. Each call into the backend
is guarded (B19). After a failure or a stop the remaining steps are skipped with the reason. Every outcome is an
event. An output (sink) that fails is dropped, never stops the run, and is told at once to the other outputs
(``RunNotice``) and again at the end."""

import threading
import time
import traceback
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Generic, TypeVar, assert_never

from csorchestrator.backends.backend import Backend, BackendRun, Places, RunInfo, StepContext
from csorchestrator.domain.claims import ClaimTable
from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.events import (
    RunEvent,
    RunFinished,
    RunNotice,
    RunStarted,
    Status,
    StepFinished,
    StepReused,
    StepSkipped,
    StepStarted,
)
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Plan, PlanEntry, Reused, Selected, Skipped, SkipReason
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import ActionRun, Step
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.guard import internal_error, write_bug_report
from csorchestrator.foundation.cancel import CancellationToken

C = TypeVar("C", bound=StepContext)
T = TypeVar("T")

CONCURRENT_STEPS = 6
"""At most this many concurrent steps at once (checkouts: network and disk bound)."""


def concurrent_groups(entries: Sequence[PlanEntry]) -> list[tuple[PlanEntry, ...]]:
    """The entries in groups run at the same time: consecutive concurrent kinds, none needing another of the group;
    every other entry alone."""
    groups: list[tuple[PlanEntry, ...]] = []
    for entry in entries:
        last = groups[-1] if groups else ()
        joins = (
            type(entry.step).concurrent
            and last
            and type(last[0].step).concurrent
            and not set(entry.step.needs) & {e.step.id for e in last}
        )
        if joins:
            groups[-1] = (*last, entry)
        else:
            groups.append((entry,))
    return groups


def new_run_id() -> str:
    """``20261203T101215.123Z-1a2b3c``: the UTC start to the millisecond first, so that the ids sort by time."""
    return f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S.%f')[:-3]}Z-{uuid.uuid4().hex[:6]}"


@dataclass(frozen=True, kw_only=True)
class RunOutcome:
    run_id: str
    status: Status
    diagnostics: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True)
class _Crashed:
    """A guarded call raised: its diagnostic (with the bug report)."""

    diagnostic: Diagnostic


def _has_errors(diagnostics: tuple[Diagnostic, ...]) -> bool:
    return any(d.level is Level.ERROR for d in diagnostics)


class Executor(Generic[C]):
    def __init__(
        self, *, plan: Plan, backend: Backend[C], bus: EventBus, workspace: Path, project: Path | None = None
    ) -> None:
        self.plan = plan
        self.backend = backend
        self.bus = bus
        self.workspace = workspace
        self.project = project
        self.token = CancellationToken()
        self.run_id = new_run_id()
        self._notices: list[Diagnostic] = []
        self._notices_lock = threading.Lock()

    def stop(self) -> None:
        """Ask the run to stop: the running command is killed, the remaining steps are skipped. Thread-safe."""
        self.token.cancel()

    def run(self) -> RunOutcome:
        """Run the plan on this thread; never raises."""
        started = time.monotonic()
        self._publish(RunStarted(run_id=self.run_id, plan=self.plan))
        places = Places(workspace=self.workspace, project=self.project)
        preflight = self._guard("the preflight of the backend", lambda: self.backend.preflight(self.plan, places))
        problems = (preflight.diagnostic,) if isinstance(preflight, _Crashed) else preflight
        if _has_errors(problems):
            return self._finish(Status.FAILED, started, problems)

        claims = ClaimTable()  # the plan validated them: no conflict among the declared ones
        for entry in self.plan.entries:
            for claim in entry.step.claims():
                claims.add(entry.step.key, claim)
        info = RunInfo(
            run_id=self.run_id,
            plan=self.plan,
            workspace=self.workspace,
            project=self.project,
            token=self.token,
            publish=self._publish,
            claims=claims,
        )
        backend_run = self._guard("the start of the backend", lambda: self.backend.begin(info))
        if isinstance(backend_run, _Crashed):
            return self._finish(Status.FAILED, started, (*problems, backend_run.diagnostic))

        status = Status.SUCCESS
        for group in concurrent_groups(self.plan.entries):
            if len(group) == 1:
                status = self._entry(group[0], backend_run, status)
            else:
                status = self._group(group, backend_run, status)
        if self.token.cancelled:
            status = Status.INTERRUPTED

        finished = self._guard("the end of the backend", lambda: backend_run.finish(status))
        ending = (finished.diagnostic,) if isinstance(finished, _Crashed) else finished.diagnostics
        if _has_errors(ending) and status is Status.SUCCESS:
            status = Status.FAILED
        return self._finish(status, started, (*problems, *ending))

    def _group(self, group: tuple[PlanEntry, ...], backend_run: BackendRun[C], status: Status) -> Status:
        """Run the entries of a group at the same time; after a failure, those not started yet are skipped."""
        lock = threading.Lock()
        current = [status]

        def one(entry: PlanEntry) -> None:
            with lock:
                before = current[0]
            after = self._entry(entry, backend_run, before)
            with lock:
                if current[0] is Status.SUCCESS:
                    current[0] = after

        with ThreadPoolExecutor(
            max_workers=min(CONCURRENT_STEPS, len(group)), thread_name_prefix=f"csorchestrator-{self.run_id}"
        ) as pool:
            for future in [pool.submit(one, entry) for entry in group]:
                future.result()  # a bug in the executor itself: raised here, as from a step run alone
        return current[0]

    def _entry(self, entry: PlanEntry, backend_run: BackendRun[C], status: Status) -> Status:
        """Run or skip one entry; the run's status after it."""
        step = entry.step
        match entry.decision:
            case Skipped(reason=reason):
                self._publish(StepSkipped(run_id=self.run_id, step=step.key, reason=reason))
                return status
            case _ if status is not Status.SUCCESS or self.token.cancelled:
                reason = SkipReason.STOPPED if self.token.cancelled else SkipReason.EARLIER_FAILURE
                self._publish(StepSkipped(run_id=self.run_id, step=step.key, reason=reason))
                return status
            case Reused(by=by):
                self._publish(StepReused(run_id=self.run_id, step=step.key, by=by))
                return status
            case Selected(runs=runs):
                for run in runs:
                    action_status = self._run_action(step, run, backend_run)
                    if action_status is not Status.SUCCESS:
                        return action_status
                return status
            case _:  # pragma: no cover - mypy proves every decision is matched
                assert_never(entry.decision)

    def _run_action(self, step: Step, run: ActionRun, backend_run: BackendRun[C]) -> Status:
        action = run.action
        handler = self.backend.handler_for(step)
        assert handler is not None  # the preflight checked it
        self._publish(
            StepStarted(run_id=self.run_id, step=step.key, action=action.name, configurations=run.configurations)
        )
        started = time.monotonic()
        where = f"the {action.name!r} action of {step.key.describe()!r}"
        context = self._guard(where, lambda: backend_run.context(step, action, run.configurations), step.key)
        outcome: Result[None] | _Crashed = (
            context if isinstance(context, _Crashed) else self._guard(where, lambda: handler(step, context), step.key)
        )
        if isinstance(outcome, _Crashed):
            diagnostics: tuple[Diagnostic, ...] = (outcome.diagnostic,)
            status = Status.FAILED
        else:
            assert not isinstance(context, _Crashed)
            late = tuple(d for d in context.claim_problems if d not in outcome.diagnostics)
            diagnostics = (*outcome.diagnostics, *late)
            status = Status.FAILED if _has_errors(diagnostics) else Status.SUCCESS
            if self.token.cancelled:  # stopped: whatever the handler made of it, not a failure
                status = Status.INTERRUPTED
        self._publish(
            StepFinished(
                run_id=self.run_id,
                step=step.key,
                action=action.name,
                status=status,
                duration_s=time.monotonic() - started,
                diagnostics=diagnostics,
            )
        )
        return status

    def _guard(self, where: str, call: Callable[[], T], step: StepKey | None = None) -> T | _Crashed:
        """The guard of a call into the backend or a handler (B19): an exception is a diagnostic and a bug report."""
        try:
            return call()
        except Exception as e:
            report = write_bug_report(self.workspace, where, e, traceback.format_exc(), self.bus.recent)
            return _Crashed(internal_error(where, e, report, step=step))

    def _publish(self, event: RunEvent) -> None:
        """Publish, then tell the remaining outputs at once about any output that failed (B19: never silent)."""
        self.bus.publish(event)
        while failures := self.bus.take_failures():
            for failure in failures:
                where = f"the output {failure.sink!r}"
                report = write_bug_report(self.workspace, where, failure.error, failure.traceback, self.bus.recent)
                diagnostic = internal_error(where, failure.error, report)
                with self._notices_lock:
                    self._notices.append(diagnostic)
                self.bus.publish(RunNotice(run_id=self.run_id, diagnostic=diagnostic))

    def _finish(self, status: Status, started: float, diagnostics: tuple[Diagnostic, ...]) -> RunOutcome:
        with self._notices_lock:
            diagnostics += tuple(self._notices)
        self._publish(
            RunFinished(
                run_id=self.run_id, status=status, duration_s=time.monotonic() - started, diagnostics=diagnostics
            )
        )
        return RunOutcome(run_id=self.run_id, status=status, diagnostics=diagnostics)

    def start(self) -> "RunningExecution[C]":
        """Run the plan on a worker thread; the UIs use this (B18)."""
        return RunningExecution(self)


class RunningExecution(Generic[C]):
    def __init__(self, executor: Executor[C]) -> None:
        self._executor = executor
        self._outcome: RunOutcome | None = None
        # The end is an Event, not Thread.join: a join interrupted by Ctrl-C can report a live thread as ended
        # (CPython 3.11), an interrupted Event.wait cannot.
        self._ended = threading.Event()
        self._thread = threading.Thread(target=self._target, name=f"csorchestrator-run-{executor.run_id}", daemon=True)
        self._thread.start()

    def _target(self) -> None:
        try:
            self._outcome = self._executor.run()
        finally:
            self._ended.set()

    @property
    def run_id(self) -> str:
        return self._executor.run_id

    def stop(self) -> None:
        self._executor.stop()

    def wait(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds; True when the run has ended. Safe to interrupt (Ctrl-C)."""
        return self._ended.wait(timeout)

    def join(self) -> RunOutcome:
        """Wait for the end of the run: its outcome."""
        while not self._ended.wait(0.2):  # short waits: Ctrl-C stays responsive
            pass  # pragma: no cover - only when the run outlasts a wait
        assert self._outcome is not None  # run() never raises
        return self._outcome
