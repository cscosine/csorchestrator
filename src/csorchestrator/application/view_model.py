"""The view-model of a run (B18): plain Python, no UI toolkit. It folds the events of a run into a state the TUI and
the GUI only draw, and offers the commands they call: run a profile, stop, retry a step, run an extra of a step.

Threads: the events come from the run's worker thread. The view-model is thread-safe and never calls a UI toolkit;
it tells its UI that something changed by calling ``wake`` (from any thread, the caller's included), once until the
UI takes the changes (``take_changes``, on its own thread): a run printing thousands of lines costs a few wakes, not
one per line. The changes name what changed (the run, a step, the new lines of a step's log), so that a UI redraws a
row, not the tree.

Questions are the UI's: a command that needs a confirmation (a destructive action) returns a ``Confirm`` with the
question; the UI asks it and calls ``go()`` on a yes. The view-model never decides for the user.

The last outcome of each step comes from the history of the runs: display only, never used to decide (B17).
"""

import dataclasses
import threading
import traceback
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from typing import assert_never

from csorchestrator.application.session import Session, destructive_actions
from csorchestrator.backends.local import LocalContext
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
from csorchestrator.domain.plan import Decision, Plan, Selected, SkipReason
from csorchestrator.domain.profile import KeyTarget, NamedActions, Profile, Selection
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Action
from csorchestrator.engine.executor import RunningExecution
from csorchestrator.engine.guard import internal_error, write_bug_report
from csorchestrator.engine.history import StepOutcome
from csorchestrator.engine.profiles import Available

LOG_LINES = 10_000
"""The lines of a step's log kept in memory; the whole log is in the run folder."""

Wake = Callable[[], None]


class ViewCode(StrEnum):
    BUSY = "view.busy"
    STEP_UNKNOWN = "view.step.unknown"


class StepStatus(Enum):
    PENDING = "pending"  # selected, not started yet
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    SKIPPED = "skipped"
    REUSED = "reused"


class RunPhase(Enum):
    IDLE = "idle"  # no run yet
    RUNNING = "running"
    STOPPING = "stopping"  # asked to stop, not ended yet
    SUCCESS = "success"
    FAILED = "failed"
    INTERRUPTED = "interrupted"

    @property
    def active(self) -> bool:
        return self in (RunPhase.RUNNING, RunPhase.STOPPING)


_FINISHED = {
    Status.SUCCESS: (StepStatus.SUCCESS, RunPhase.SUCCESS),
    Status.FAILED: (StepStatus.FAILED, RunPhase.FAILED),
    Status.INTERRUPTED: (StepStatus.INTERRUPTED, RunPhase.INTERRUPTED),
}


@dataclass(frozen=True, kw_only=True)
class LogLine:
    action: str
    text: str
    stream: Stream = Stream.STDOUT


@dataclass(frozen=True, kw_only=True)
class LastOutcome:
    """How the step ended the last time a run did something with it (a skipped step does nothing)."""

    outcome: StepOutcome
    run_id: str
    action: str | None


@dataclass(frozen=True, kw_only=True)
class StepRow:
    """A step as drawn: what the recipe says, what the plan decided, what the run did."""

    key: StepKey
    title: str
    tags: frozenset[str]
    extras: tuple[Action, ...]
    decision: Decision | None = None  # none: no profile previewed or run yet
    status: StepStatus | None = None  # none: not in a run yet
    action: str | None = None  # the running action, else the last one run
    duration_s: float | None = None  # the actions run, together
    diagnostics: tuple[Diagnostic, ...] = ()
    skip_reason: SkipReason | None = None
    reused_by: StepKey | None = None
    log_dropped: int = 0  # the earliest lines no longer in memory (still in the run folder)
    last: LastOutcome | None = None

    @property
    def label(self) -> str:
        return self.key.describe()


@dataclass(frozen=True)
class TreeNode:
    """A step id and its steps: one (a leaf), or one per variant."""

    step_id: str
    keys: tuple[StepKey, ...]


@dataclass(frozen=True, kw_only=True)
class RunView:
    phase: RunPhase = RunPhase.IDLE
    run_id: str | None = None
    profile: str | None = None
    duration_s: float | None = None
    diagnostics: tuple[Diagnostic, ...] = ()  # the plan's warnings, then the run's own at its end
    notices: tuple[Diagnostic, ...] = ()  # the problems of the run itself, as they happen


@dataclass(frozen=True, kw_only=True)
class ViewState:
    """A snapshot: the UI draws it, nothing in it changes."""

    run: RunView
    tree: tuple[TreeNode, ...]
    rows: Mapping[StepKey, StepRow]
    profiles: tuple[Available, ...]
    history: tuple[Diagnostic, ...]  # runs whose record cannot be read

    def row(self, key: StepKey) -> StepRow:
        return self.rows[key]


@dataclass(frozen=True, kw_only=True)
class Changes:
    """What changed since the last ``take_changes``. ``everything``: redraw it all (a new plan, a new run, the end
    of a run); the logs were cleared then, ``lines`` holds what came after."""

    everything: bool = False
    run: bool = False
    steps: frozenset[StepKey] = frozenset()
    lines: Mapping[StepKey, tuple[LogLine, ...]] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not (self.everything or self.run or self.steps or self.lines)


@dataclass(frozen=True)
class Started:
    run_id: str


@dataclass(frozen=True)
class Done:
    message: str


@dataclass(frozen=True)
class Refused:
    diagnostics: tuple[Diagnostic, ...]


@dataclass(frozen=True)
class Confirm:
    """A question for the user; ``go()`` on a yes, nothing on a no."""

    question: str
    go: Callable[[], "Request"]


Request = Started | Done | Refused | Confirm
"""What a command did: a closed set, matched by the UI (``assert_never``)."""


class _Pending:
    """The changes not taken yet."""

    def __init__(self) -> None:
        self.everything = False
        self.run = False
        self.steps: set[StepKey] = set()
        self.lines: dict[StepKey, deque[LogLine]] = {}
        self.woken = False  # the UI was woken for these changes

    @property
    def empty(self) -> bool:
        return not (self.everything or self.run or self.steps or self.lines)

    def take(self) -> Changes:
        changes = Changes(
            everything=self.everything,
            run=self.run,
            steps=frozenset(self.steps),
            lines={key: tuple(lines) for key, lines in self.lines.items()},
        )
        self.everything, self.run, self.woken = False, False, False
        self.steps, self.lines = set(), {}
        return changes


class RunViewModel:
    def __init__(self, session: Session, *, wake: Wake | None = None) -> None:
        self._session = session
        self._wake = wake
        self._lock = threading.RLock()
        steps = session.recipe.steps
        self._rows: dict[StepKey, StepRow] = {
            s.key: StepRow(key=s.key, title=s.title, tags=s.tags, extras=s.extras) for s in steps
        }
        ids: dict[str, list[StepKey]] = {}
        for step in steps:
            ids.setdefault(step.id, []).append(step.key)
        self._tree = tuple(TreeNode(step_id, tuple(keys)) for step_id, keys in ids.items())
        self._logs: dict[StepKey, deque[LogLine]] = {key: deque(maxlen=LOG_LINES) for key in self._rows}
        self._run = RunView()
        self._history: tuple[Diagnostic, ...] = ()
        self._pending = _Pending()
        self._running: RunningExecution[LocalContext] | None = None
        self._stop_asked = False
        self._load_last()

    # --- what the UI draws ---

    def state(self) -> ViewState:
        with self._lock:
            return ViewState(
                run=self._run,
                tree=self._tree,
                rows=dict(self._rows),
                profiles=self._session.available,
                history=self._history,
            )

    def log(self, key: StepKey) -> tuple[LogLine, ...]:
        """The lines of a step kept in memory (``StepRow.log_dropped``: the ones before them)."""
        with self._lock:
            return tuple(self._logs[key])

    def take_changes(self) -> Changes:
        """What changed since the last call; the next change wakes the UI again."""
        with self._lock:
            return self._pending.take()

    # --- commands ---

    def preview(self, profile_name: str) -> Request:
        """Show what a profile would do with each step (``StepRow.decision``), without running it."""
        with self._lock:
            if self._run.phase.active:
                return self._busy()
            planned = self._session.plan(profile_name)
            if planned.value is None:
                return Refused(planned.diagnostics)
            self._apply_plan(planned.value, status=False)
        self._notify()
        return Done(f"profile {profile_name}: {len(planned.value.selected)} step(s) would run")

    def run(self, profile_name: str) -> Request:
        if self.running:
            return self._busy()
        return self._launch(self._session.plan(profile_name))

    def retry(self, key: StepKey) -> Request:
        """Run one step again, its default action alone."""
        return self._single(key, Profile(name="retry", selections=(Selection(target=KeyTarget(key)),)))

    def extra(self, key: StepKey, action: str) -> Request:
        """Run one action of one step (an extra, or the default one by its name)."""
        selection = Selection(target=KeyTarget(key), actions=NamedActions((action,)))
        return self._single(key, Profile(name="extra", selections=(selection,)))

    def stop(self) -> None:
        """Stop the run: its commands are killed, the remaining steps skipped. Nothing to do without a run."""
        with self._lock:
            if not self._run.phase.active:
                return
            self._run = dataclasses.replace(self._run, phase=RunPhase.STOPPING)
            self._pending.run = True
            self._stop_asked = True
            running = self._running
        if running is not None:  # else the run is starting: stopped as soon as it has started
            running.stop()
        self._notify()

    def clean_history(self) -> Request:
        """Delete every run of the workspace (asked first)."""
        if self.running:
            return self._busy()
        root = self._session.history.root
        return Confirm(f"delete every run in {root}?", self._clean)

    @property
    def running(self) -> bool:
        with self._lock:
            return self._run.phase.active

    def wait(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for the run to end; True when no run is going on."""
        with self._lock:
            running = self._running
        return running is None or running.wait(timeout)

    # --- the commands' parts ---

    def _busy(self) -> Refused:
        return Refused((Diagnostic.error(ViewCode.BUSY, "a run is going on", hint="stop it, or wait for its end"),))

    def _single(self, key: StepKey, profile: Profile) -> Request:
        if key not in self._rows:
            return Refused((Diagnostic.error(ViewCode.STEP_UNKNOWN, f"no step {key.describe()!r} in the recipe"),))
        if self.running:
            return self._busy()
        return self._launch(self._session.plan_for(profile))

    def _launch(self, planned: Result[Plan]) -> Request:
        plan = planned.value
        if plan is None:
            return Refused(planned.diagnostics)
        destructive = destructive_actions(plan)
        if destructive:
            question = "destructive: " + ", ".join(destructive) + ". Go on?"
            return Confirm(question, lambda: self._start(plan, planned.diagnostics))
        return self._start(plan, planned.diagnostics)

    def _start(self, plan: Plan, warnings: tuple[Diagnostic, ...]) -> Request:
        with self._lock:
            if self._run.phase.active:
                return self._busy()
            self._apply_plan(plan, status=True)
            self._run = RunView(phase=RunPhase.RUNNING, profile=plan.profile.name, diagnostics=warnings)
            self._running, self._stop_asked = None, False
        self._notify()
        try:
            running = self._session.start(plan, [self._on_event])
        except Exception as e:  # the guard of a UI command (B19)
            diagnostic = self._report("the start of a run", e)
            with self._lock:
                self._run = dataclasses.replace(self._run, phase=RunPhase.FAILED, diagnostics=(*warnings, diagnostic))
                self._pending.run = True
            self._notify()
            return Refused((diagnostic,))
        with self._lock:
            self._running = running
            stop = self._stop_asked
        if stop:
            running.stop()
        return Started(running.run_id)

    def _clean(self) -> Request:
        if self.running:
            return self._busy()
        deleted = self._session.history.clean()
        with self._lock:
            self._load_last()
            self._pending.everything = True
        self._notify()
        return Done(f"{deleted} run(s) deleted")

    def _apply_plan(self, plan: Plan, *, status: bool) -> None:
        """The plan's decisions on every row; ``status``: a new run, the rows and the logs start over."""
        for entry in plan.entries:
            row = self._rows[entry.step.key]
            if status:
                row = StepRow(key=row.key, title=row.title, tags=row.tags, extras=row.extras, last=row.last)
                row = dataclasses.replace(
                    row, status=StepStatus.PENDING if isinstance(entry.decision, Selected) else None
                )
                self._logs[row.key].clear()
            self._rows[row.key] = dataclasses.replace(row, decision=entry.decision)
        self._pending.everything = True
        if status:
            self._pending.lines.clear()

    def _load_last(self) -> None:
        """The last outcome of each step, from the history (newest run first)."""
        listed = self._session.history.runs()
        self._history = listed.diagnostics
        keys = {key.describe(): key for key in self._rows}
        last: dict[StepKey, LastOutcome] = {}
        for run in listed.value or ():
            in_run: dict[StepKey, LastOutcome] = {}
            for step in run.steps:
                key = keys.get(step.label)
                if key is not None and step.outcome is not StepOutcome.SKIPPED:
                    in_run[key] = LastOutcome(outcome=step.outcome, run_id=run.run_id, action=step.action)
            for key, outcome in in_run.items():
                last.setdefault(key, outcome)
        for key, row in self._rows.items():
            self._rows[key] = dataclasses.replace(row, last=last.get(key))

    # --- the events of the run ---

    def _on_event(self, event: RunEvent) -> None:
        """The sink of the run, on its worker thread; guarded: a bug here is a notice, the UI keeps up (B19)."""
        with self._lock:
            try:
                self._fold(event)
            except Exception as e:
                diagnostic = self._report(f"the view-model, on {type(event).__name__}", e)
                self._run = dataclasses.replace(self._run, notices=(*self._run.notices, diagnostic))
                self._pending.run = True
        self._notify()

    def _fold(self, event: RunEvent) -> None:
        match event:
            case RunStarted(run_id=run_id):
                self._run = dataclasses.replace(self._run, run_id=run_id)
                self._pending.run = True
            case StepStarted(step=step, action=action):
                self._update(dataclasses.replace(self._rows[step], status=StepStatus.RUNNING, action=action))
            case StepOutput(step=step, line=line, stream=stream):
                row = self._rows[step]
                logged = LogLine(action=row.action or "", text=line, stream=stream)
                log = self._logs[step]
                if len(log) == log.maxlen:
                    self._rows[step] = dataclasses.replace(row, log_dropped=row.log_dropped + 1)
                log.append(logged)
                self._pending.lines.setdefault(step, deque(maxlen=LOG_LINES)).append(logged)
            case StepFinished():
                row = self._rows[event.step]
                self._update(
                    dataclasses.replace(
                        row,
                        status=_FINISHED[event.status][0],
                        duration_s=(row.duration_s or 0.0) + event.duration_s,
                        diagnostics=(*row.diagnostics, *event.diagnostics),
                    )
                )
            case StepSkipped(step=step, reason=reason):
                self._update(dataclasses.replace(self._rows[step], status=StepStatus.SKIPPED, skip_reason=reason))
            case StepReused(step=step, by=by):
                self._update(dataclasses.replace(self._rows[step], status=StepStatus.REUSED, reused_by=by))
            case RunNotice(diagnostic=diagnostic):
                self._run = dataclasses.replace(self._run, notices=(*self._run.notices, diagnostic))
                self._pending.run = True
            case RunFinished(status=status, duration_s=duration_s, diagnostics=diagnostics):
                self._run = dataclasses.replace(
                    self._run,
                    phase=_FINISHED[status][1],
                    duration_s=duration_s,
                    diagnostics=(*self._run.diagnostics, *diagnostics),
                )
                self._load_last()  # the record of this run is written: it is the last one now
                self._pending.everything = True
            case _:  # pragma: no cover - mypy proves every event is matched
                assert_never(event)

    def _update(self, row: StepRow) -> None:
        self._rows[row.key] = row
        self._pending.steps.add(row.key)

    # --- waking the UI ---

    def _notify(self) -> None:
        """Wake the UI when there is something to take; once until it takes it."""
        with self._lock:
            wake = self._wake if not self._pending.empty and not self._pending.woken else None
            if wake is not None:
                self._pending.woken = True
        if wake is None:
            return
        try:
            wake()
        except Exception as e:  # the UI's callback: dropped, said in the notices (B19)
            diagnostic = self._report("the wake-up of the UI", e)
            with self._lock:
                self._wake = None
                self._run = dataclasses.replace(self._run, notices=(*self._run.notices, diagnostic))
                self._pending.run = True

    def _report(self, where: str, error: Exception) -> Diagnostic:
        report = write_bug_report(self._session.workspace, where, error, traceback.format_exc(), ())
        return internal_error(where, error, report)
