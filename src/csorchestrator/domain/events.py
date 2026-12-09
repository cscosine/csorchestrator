"""The events of a run (B2): every output (console, Markdown, TUI, GUI, run record) is a subscriber of these."""

from dataclasses import dataclass
from enum import Enum

from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Plan, SkipReason
from csorchestrator.foundation.stream import Stream as Stream  # re-exported: the stream of a StepOutput


class Status(Enum):
    SUCCESS = "success"
    FAILED = "failed"
    INTERRUPTED = "interrupted"  # stopped on request


@dataclass(frozen=True, kw_only=True)
class Event:
    """Base of every event; ``run_id`` tells runs apart when several sinks or UIs share a bus."""

    run_id: str


@dataclass(frozen=True, kw_only=True)
class RunStarted(Event):
    plan: Plan


@dataclass(frozen=True, kw_only=True)
class StepStarted(Event):
    step: StepKey
    action: str
    configurations: tuple[Configuration, ...] = ()
    """What the action runs on (none: a step without configurations)."""


@dataclass(frozen=True, kw_only=True)
class StepOutput(Event):
    step: StepKey
    line: str
    stream: Stream = Stream.STDOUT


@dataclass(frozen=True, kw_only=True)
class StepFinished(Event):
    step: StepKey
    action: str
    status: Status
    duration_s: float
    diagnostics: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True, kw_only=True)
class StepSkipped(Event):
    step: StepKey
    reason: SkipReason


@dataclass(frozen=True, kw_only=True)
class StepReused(Event):
    """The step's work is done by an earlier one, ``by`` (the same claims and actions)."""

    step: StepKey
    by: StepKey


@dataclass(frozen=True, kw_only=True)
class RunNotice(Event):
    """A problem of the run itself, told when it happens (e.g. an output that failed and was dropped); also in the
    ``RunFinished`` diagnostics."""

    diagnostic: Diagnostic


@dataclass(frozen=True, kw_only=True)
class RunFinished(Event):
    status: Status
    duration_s: float
    diagnostics: tuple[Diagnostic, ...] = ()


RunEvent = RunStarted | StepStarted | StepOutput | StepFinished | StepSkipped | StepReused | RunNotice | RunFinished
"""Every event of a run: a sink matches them all (``match`` + ``assert_never``), so a new event is never ignored."""
