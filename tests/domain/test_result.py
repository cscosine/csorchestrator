from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.result import Result


def test_success_is_ok_with_its_value_and_warnings() -> None:
    warning = Diagnostic.warning("w.code", "careful")
    result = Result.success(42, [warning])
    assert result.ok
    assert result.value == 42
    assert result.warnings == (warning,)
    assert result.errors == ()


def test_failure_has_no_value_and_its_errors() -> None:
    error = Diagnostic.error("e.code", "broken", step_id="a", hint="fix it")
    result: Result[int] = Result.failure([error, Diagnostic.info("i.code", "note")])
    assert not result.ok
    assert result.value is None
    assert result.errors == (error,)
    assert error.level is Level.ERROR and error.step_id == "a" and error.hint == "fix it"


def test_a_none_result_is_ok_without_errors() -> None:
    assert Result[None].success(None).ok
