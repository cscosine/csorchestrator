"""The events of a run (B2): every output (console, Markdown, TUI, GUI, run record) is a subscriber of these."""

from dataclasses import dataclass
from enum import Enum

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.plan import Plan


class Status(Enum):
    SUCCESS = "success"
    FAILED = "failed"
    INTERRUPTED = "interrupted"  # stopped on request
    SKIPPED = "skipped"


class Stream(Enum):
    STDOUT = "stdout"
    STDERR = "stderr"


@dataclass(frozen=True, kw_only=True)
class Event:
    """Base of every event; ``run_id`` tells runs apart when several sinks or UIs share a bus."""

    run_id: str


@dataclass(frozen=True, kw_only=True)
class RunStarted(Event):
    plan: Plan


@dataclass(frozen=True, kw_only=True)
class StepStarted(Event):
    step_id: str
    action: str


@dataclass(frozen=True, kw_only=True)
class StepOutput(Event):
    step_id: str
    line: str
    stream: Stream = Stream.STDOUT


@dataclass(frozen=True, kw_only=True)
class StepFinished(Event):
    step_id: str
    action: str
    status: Status
    duration_s: float
    diagnostics: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True, kw_only=True)
class StepSkipped(Event):
    step_id: str
    reason: str


@dataclass(frozen=True, kw_only=True)
class RunFinished(Event):
    status: Status
    duration_s: float
    diagnostics: tuple[Diagnostic, ...] = ()
