"""Diagnostics: what went wrong (or is worth saying), where, and what to do about it."""

from dataclasses import dataclass
from enum import Enum


class Level(Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True, kw_only=True)
class Diagnostic:
    """A message for the user: ``code`` is stable (tests and tools match it), ``message`` and ``hint`` are prose."""

    level: Level
    code: str
    message: str
    step_id: str | None = None
    hint: str | None = None

    @classmethod
    def error(cls, code: str, message: str, *, step_id: str | None = None, hint: str | None = None) -> "Diagnostic":
        return cls(level=Level.ERROR, code=code, message=message, step_id=step_id, hint=hint)

    @classmethod
    def warning(cls, code: str, message: str, *, step_id: str | None = None, hint: str | None = None) -> "Diagnostic":
        return cls(level=Level.WARNING, code=code, message=message, step_id=step_id, hint=hint)

    @classmethod
    def info(cls, code: str, message: str, *, step_id: str | None = None, hint: str | None = None) -> "Diagnostic":
        return cls(level=Level.INFO, code=code, message=message, step_id=step_id, hint=hint)
