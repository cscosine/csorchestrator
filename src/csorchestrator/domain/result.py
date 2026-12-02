"""Result: a value and the diagnostics gathered making it. Expected failures are results, never exceptions (B19)."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Generic, TypeVar

from csorchestrator.domain.diagnostic import Diagnostic, Level

T = TypeVar("T")


@dataclass(frozen=True)
class Result(Generic[T]):
    """``ok`` when no diagnostic is an error; then ``value`` is the result (``None`` only for a ``Result[None]``)."""

    value: T | None = None
    diagnostics: tuple[Diagnostic, ...] = ()

    @classmethod
    def success(cls, value: T, diagnostics: Iterable[Diagnostic] = ()) -> "Result[T]":
        return cls(value=value, diagnostics=tuple(diagnostics))

    @classmethod
    def failure(cls, diagnostics: Iterable[Diagnostic]) -> "Result[T]":
        """No value; ``diagnostics`` holds at least one error (else the result would be ``ok``)."""
        return cls(value=None, diagnostics=tuple(diagnostics))

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def errors(self) -> tuple[Diagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.level is Level.ERROR)

    @property
    def warnings(self) -> tuple[Diagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.level is Level.WARNING)
