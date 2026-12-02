from enum import StrEnum

from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.result import Result


class Code(StrEnum):
    W = "w.code"
    E = "e.code"
    I = "i.code"  # noqa: E741


def test_success_is_ok_with_its_value_and_warnings() -> None:
    warning = Diagnostic.warning(Code.W, "careful")
    result = Result.success(42, [warning])
    assert result.ok
    assert result.value == 42
    assert result.warnings == (warning,)
    assert result.errors == ()


def test_failure_has_no_value_and_its_errors() -> None:
    error = Diagnostic.error(Code.E, "broken", step=StepKey("a"), hint="fix it")
    result: Result[int] = Result.failure([error, Diagnostic.info(Code.I, "note")])
    assert not result.ok
    assert result.value is None
    assert result.errors == (error,)
    assert error.level is Level.ERROR and error.step == StepKey("a") and error.hint == "fix it"
    assert error.code == "e.code"  # a code is its stable string too


def test_a_none_result_is_ok_without_errors() -> None:
    assert Result[None].success(None).ok
