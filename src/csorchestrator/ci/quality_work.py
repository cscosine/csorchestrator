"""The quality checks of one built repository, from plain values: the same on a developer's machine (the quality step
of ``backends.local_quality``) and on a runner (``csorchestrator-ci quality``). Its build configured again (already
built: fast), then every check asked, each even when another failed. A check the project's build does not have is an
error before any runs; one it has and nobody asked for, a warning."""

import json
import re
import shlex
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePath
from typing import assert_never

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.quality import CHECKS_FILE, Check, commands
from csorchestrator.domain.result import Result
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.process import Exited, Stopped, run_process
from csorchestrator.foundation.stream import Stream

CLANG_TIDY = "clang-tidy"
ERRORS_SHOWN = 50
"""The most errors of clang-tidy in the summary: all of them are in the output."""


class QualityCode(StrEnum):
    CLANG_TIDY = "quality.clang-tidy"
    CONFIGURE = "quality.configure"
    NO_CHECKS_FILE = "quality.no-checks-file"
    NOT_SUPPORTED = "quality.not-supported"
    NOT_ASKED = "quality.not-asked"
    FAILED = "quality.failed"
    STOPPED = "quality.stopped"


@dataclass(frozen=True, kw_only=True)
class QualityWork:
    """The ``checks`` of ``repo``: its ``source`` and ``build`` folders, its configure preset (the variant's name).
    ``clang_tidy``: the version of the check tidy, looked for in ``tools`` (if any) before the ``PATH``."""

    repo: str
    variant: str
    source: PurePath
    build: PurePath
    checks: tuple[Check, ...]
    clang_tidy: str | None = None
    tools: PurePath | None = None


def find_clang_tidy(version: str, tools: PurePath | None) -> Path | None:
    """The clang-tidy of exactly this version: in ``tools``, else on the ``PATH``; ``None``: neither."""
    for folder in (*((str(tools),) if tools is not None else ()), None):
        found = shutil.which(CLANG_TIDY, path=folder)
        if found is not None and _version_of(found) == version:
            return Path(found).absolute()
    return None


def _version_of(executable: str) -> str | None:
    try:
        asked = subprocess.run([executable, "--version"], capture_output=True, text=True, check=False)
    except OSError:
        return None
    found = re.search(r"LLVM version ([0-9.]+)", asked.stdout)
    return found[1] if found else None


def make_quality(
    work: QualityWork, token: CancellationToken, say: Callable[[str], object], summary: Path | None = None
) -> Result[None]:
    """``summary``: a Markdown file the results are added to (a job's summary on GitHub)."""
    source, build = Path(work.source), Path(work.build)
    configure = ["cmake", "--preset", work.variant]
    if Check.TIDY in work.checks:
        tool = find_clang_tidy(work.clang_tidy, work.tools) if work.clang_tidy is not None else None
        if tool is None:
            return _error(QualityCode.CLANG_TIDY, f"{work.repo}: no clang-tidy {work.clang_tidy or ''}".rstrip())
        configure.append(f"-DCSCMAKE_CLANG_TIDY={tool.as_posix()}")
    configured = _run(configure, source, token, say)
    if configured is not Outcome.PASSED:
        return _stopped() if configured is Outcome.STOPPED else _error(QualityCode.CONFIGURE, _failed(work, configure))
    supported = read_checks(build)
    if supported is None:
        message = f"{work.repo}: quality checks asked, but its build has no readable {CHECKS_FILE} ({build})"
        return _error(QualityCode.NO_CHECKS_FILE, message, "csCMake 1.3.0 or later writes it when it configures")
    lacking = [c for c in work.checks if c not in supported]
    if lacking:
        hint = "add what is missing to the project's CMake, or take the check out of CsCMake(checks=...)"
        return Result.failure(
            Diagnostic.error(
                QualityCode.NOT_SUPPORTED, f"{work.repo}: {c.value} asked, but its build has {c.needs}", hint=hint
            )
            for c in lacking
        )
    problems = [
        Diagnostic.warning(
            QualityCode.NOT_ASKED,
            f"{work.repo}: its build has the check {c.value}, the recipe does not ask for it",
            hint=f"CsCMake(..., checks=(..., Check.{c.name}))",
        )
        for c in Check
        if c in supported and c not in work.checks
    ]
    sections = []
    for check in Check:
        if check not in work.checks:
            continue
        failed = None
        for command in commands(check, work.variant):
            outcome = _run(command, source, token, say)
            if outcome is Outcome.STOPPED:
                return _stopped()
            if outcome is Outcome.FAILED:
                failed = command
                break
        if failed is not None:
            problems.append(Diagnostic.error(QualityCode.FAILED, f"{check.value}: {_failed(work, failed)}"))
        sections.append(_section(check, failed is None, source, build))
    sections += [f"⚠️ **{d.message}**" for d in problems if d.code is QualityCode.NOT_ASKED]
    text = "\n\n".join((f"### {work.repo} ({work.variant})", *sections)) + "\n"
    for line in text.splitlines():
        say(line)
    if summary is not None:
        with summary.open("a", encoding="utf-8") as file:
            file.write(text + "\n")
    errors = any(d.code is QualityCode.FAILED for d in problems)
    return Result.failure(problems) if errors else Result.success(None, problems)


def read_checks(build: Path) -> frozenset[Check] | None:
    """The checks the configured build has; ``None``: it does not say (no file, or not one of csCMake's)."""
    try:
        said = json.loads((build / CHECKS_FILE).read_text(encoding="utf-8"))["checks"]
        return frozenset(c for c in Check if c.value in said)
    except (OSError, ValueError, KeyError, TypeError):
        return None


class Outcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    STOPPED = "stopped"


def _run(command: Sequence[str], cwd: Path, token: CancellationToken, say: Callable[[str], object]) -> Outcome:
    def on_line(line: str, _: Stream) -> None:
        say(line)

    say("$ " + shlex.join(command))
    try:
        outcome = run_process(command, on_line, token, cwd=cwd)
    except OSError as e:
        say(f"cannot run {command[0]}: {e}")
        return Outcome.FAILED
    match outcome:
        case Stopped():
            return Outcome.STOPPED
        case Exited():
            return Outcome.PASSED if outcome.succeeded else Outcome.FAILED
        case _:  # pragma: no cover - every outcome is matched above
            assert_never(outcome)


def _section(check: Check, passed: bool, source: Path, build: Path) -> str:
    """The result of a check, then the summary it wrote (Markdown); of tidy, its errors."""
    parts = [f"{'✅' if passed else '❌'} **{check.value}**: {'passed' if passed else 'failed'}"]
    written = build / check.value / "summary.md"
    if written.is_file():
        parts.append(written.read_text(encoding="utf-8").strip())
    errors = _tidy_errors(source, build) if check is Check.TIDY else []
    if errors:
        parts.append("\n".join(("```text", *errors[:ERRORS_SHOWN], "```")))
        if len(errors) > ERRORS_SHOWN:
            parts.append(f"{len(errors) - ERRORS_SHOWN} more: in the output")
    return "\n\n".join(parts)


def _tidy_errors(source: Path, build: Path) -> list[str]:
    """The errors csCMake lists (``<file>:<line>:<column>: error: ...``), the files from the source folder."""
    findings = build / Check.TIDY.value / "findings.txt"
    if not findings.is_file():
        return []
    prefix = f"{source.resolve().as_posix()}/"
    lines = findings.read_text(encoding="utf-8").splitlines()
    return [line.removeprefix(prefix) for line in lines if ": error: " in line]


def _failed(work: QualityWork, command: Sequence[str]) -> str:
    return f"{work.repo}: {shlex.join(command)} failed"


def _error(code: QualityCode, message: str, hint: str | None = None) -> Result[None]:
    return Result.failure([Diagnostic.error(code, message, hint=hint)])


def _stopped() -> Result[None]:
    return _error(QualityCode.STOPPED, "stopped on request")
