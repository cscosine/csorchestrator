"""Guards (B19): an unexpected exception at a boundary becomes a diagnostic and a bug report, never a crash."""

import json
import platform
import sys
import uuid
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from enum import StrEnum
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.events import RunEvent, RunStarted
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.result import Result
from csorchestrator.domain.workspace import STATE_FOLDER

BUG_REPORTS = Path(STATE_FOLDER) / "bug-reports"


class EngineCode(StrEnum):
    INTERNAL_ERROR = "internal.error"
    BUG_REPORT_UNWRITTEN = "internal.bug-report"


def _csorchestrator_version() -> str:
    try:
        return version("csorchestrator")
    except PackageNotFoundError:  # pragma: no cover - running from a source tree without installing
        return "unknown"


def _event_line(event: RunEvent) -> str:
    if isinstance(event, RunStarted):  # the plan is long: its profile is enough here
        return f"RunStarted(run_id={event.run_id!r}, profile={event.plan.profile.name!r})"
    return f"{type(event).__name__}({json.dumps(asdict(event), default=str)})"


def write_bug_report(
    workspace: Path, where: str, error: BaseException, traceback_text: str, recent: Sequence[RunEvent]
) -> Result[Path]:
    """Write the report under ``<workspace>/.csorchestrator/bug-reports/``."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = workspace / BUG_REPORTS / f"{stamp}-{uuid.uuid4().hex[:8]}.txt"
    body = "\n".join(
        [
            "csorchestrator bug report: please attach this file to the issue.",
            "",
            f"where: {where}",
            f"error: {type(error).__name__}: {error}",
            f"csorchestrator: {_csorchestrator_version()}",
            f"python: {sys.version.split()[0]} ({platform.python_implementation()})",
            f"host: {platform.platform()}",
            "",
            "traceback:",
            traceback_text.rstrip(),
            "",
            "last events (oldest first):",
            *(_event_line(e) for e in recent),
            "",
        ]
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    except OSError as e:
        return Result.failure(
            [Diagnostic.error(EngineCode.BUG_REPORT_UNWRITTEN, f"the bug report could not be written: {e}")]
        )
    return Result.success(path)


def internal_error(
    where: str, error: BaseException, report: Result[Path], *, step: StepKey | None = None
) -> Diagnostic:
    written = report.value
    hint = f"bug report: {written}" if written is not None else "; ".join(d.message for d in report.errors)
    return Diagnostic.error(
        EngineCode.INTERNAL_ERROR,
        f"internal error in {where}: {type(error).__name__}: {error}. This looks like a csorchestrator bug.",
        step=step,
        hint=hint,
    )
