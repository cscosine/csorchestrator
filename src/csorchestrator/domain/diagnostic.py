"""Diagnostics: what went wrong (or is worth saying), where, and what to do about it."""

from dataclasses import dataclass
from enum import Enum, StrEnum

from csorchestrator.domain.key import StepKey


class Level(Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True, kw_only=True)
class Diagnostic:
    """A message for the user. ``code`` is a member of the ``StrEnum`` of codes of the module that reports it (e.g.
    ``PlanCode.STEP_ID_DUPLICATE``): stable, matched by tests and tools; ``message`` and ``hint`` are prose."""

    level: Level
    code: StrEnum
    message: str
    step: StepKey | None = None
    hint: str | None = None

    @classmethod
    def error(
        cls, code: StrEnum, message: str, *, step: StepKey | None = None, hint: str | None = None
    ) -> "Diagnostic":
        return cls(level=Level.ERROR, code=code, message=message, step=step, hint=hint)

    @classmethod
    def warning(
        cls, code: StrEnum, message: str, *, step: StepKey | None = None, hint: str | None = None
    ) -> "Diagnostic":
        return cls(level=Level.WARNING, code=code, message=message, step=step, hint=hint)

    @classmethod
    def info(cls, code: StrEnum, message: str, *, step: StepKey | None = None, hint: str | None = None) -> "Diagnostic":
        return cls(level=Level.INFO, code=code, message=message, step=step, hint=hint)
