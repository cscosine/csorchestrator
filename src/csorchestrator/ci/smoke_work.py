"""A smoke test of a deployment, from plain values: the same on a developer's machine and on a runner.

Of the archives its deployment step made, one per configuration: each extracted in a temporary folder outside the
workspace (the archive is whole, the deployment runs once moved), the program started in an empty folder with a clean
environment, then its exit code and the project's assessor. Every configuration runs, even after one that failed. What
the deployment needs of the system (``system-requirements.txt``) is installed on a runner; on a developer's machine it
is looked for, and nothing is installed."""

import contextlib
import importlib.util
import json
import os
import shlex
import shutil
import signal
import sys
import tempfile
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePath
from types import ModuleType
from typing import Any

from csorchestrator.ci.archive import extract
from csorchestrator.ci.smoke import SmokeRun
from csorchestrator.ci.system_work import install, install_command, installed, missing
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.platform import Host
from csorchestrator.domain.release import DEPLOYMENT_SUFFIX, DeploymentBuilt, Where, deployment_from_data
from csorchestrator.domain.result import Result
from csorchestrator.domain.smoke import Assessor, Placeholder
from csorchestrator.domain.system import SystemPackage, each_once, is_apt_name
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.process import Stopped, run_process
from csorchestrator.foundation.stream import Stream

REQUIREMENTS_FILE = "system-requirements.txt"
"""csCMake's, in a deployment for Linux: its ``apt install`` line."""
_APT_INSTALL = "apt install "
KEPT = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "LANG", "LC_ALL")
"""Of the caller's environment, in a clean one: the display and the locale."""
Check = Callable[[SmokeRun], object]
Say = Callable[[str], object]


class SmokeCode(StrEnum):
    NO_ARCHIVE = "smoke.no-archive"
    PROJECT_FILE = "smoke.project-file"
    ASSESSOR = "smoke.assessor"
    SYSTEM = "smoke.system"
    SYSTEM_NOT_CHECKED = "smoke.system-not-checked"
    PROGRAM = "smoke.program"
    EXIT_CODE = "smoke.exit-code"
    TIMEOUT = "smoke.timeout"
    ASSESSED = "smoke.assessed"
    STOPPED = "smoke.stopped"


@dataclass(frozen=True, kw_only=True)
class SmokeWork:
    """``command`` of ``deployment``, of its archives in ``archives``; the rest as in ``domain.smoke.SmokeTest``.
    ``project``: the folder of its files and of the assessor's. ``where``: on GitHub the system's packages are
    installed."""

    deployment: str
    command: tuple[str, ...]
    archives: PurePath
    project: PurePath
    where: Where
    exit_code: int | None = 0
    timeout: float
    clean_environment: bool = True
    environment: tuple[tuple[str, str], ...] = ()
    files: tuple[str, ...] = ()
    apt: tuple[str, ...] = ()
    assessor: Assessor | None = None


def this_host() -> Host:
    return {"win32": Host.WINDOWS, "darwin": Host.MACOS}.get(sys.platform, Host.LINUX)


def make_smoke(work: SmokeWork, token: CancellationToken, say: Say) -> Result[None]:
    lacking = project_files_missing(
        Path(work.project), (*work.files, *((work.assessor.file,) if work.assessor else ()))
    )
    if lacking:
        return Result.failure(lacking)
    check: Check | None = None
    if work.assessor is not None:
        loaded = load_assessor(Path(work.project), work.assessor)
        if loaded.value is None:
            return Result.failure(loaded.errors)
        check = loaded.value
    archives = _archives(work)
    if archives.value is None:
        return Result.failure(archives.errors)
    problems: list[Diagnostic] = []
    for built in archives.value:
        # a process of the deployment still there (Windows) keeps its files: not a failure of the test
        with tempfile.TemporaryDirectory(prefix="cs-smoke-", ignore_cleanup_errors=True) as temporary:
            done = _smoke(work, built, Path(temporary).resolve(), check, token, say)
        problems += done.diagnostics
        if token.cancelled:
            return Result.failure([_problem(SmokeCode.STOPPED, "stopped on request")])
        if any(d.code is SmokeCode.SYSTEM for d in done.errors):  # the same in every configuration
            break
    return Result(None, tuple(problems))  # failed when one of them is an error


def project_files_missing(project: Path | None, files: Sequence[str]) -> list[Diagnostic]:
    """An error per file of the project a smoke test names and that is not there."""
    return [
        _problem(SmokeCode.PROJECT_FILE, f"{file}: not in the project ({project})")
        for file in files
        if project is None or not (project / file).exists()
    ]


def _archives(work: SmokeWork) -> Result[tuple[DeploymentBuilt, ...]]:
    folder = Path(work.archives)
    files = sorted(folder.glob("*" + DEPLOYMENT_SUFFIX)) if folder.is_dir() else []
    if len(files) != 1:
        message = f"no archives of the deployment {work.deployment} in {folder}"
        hint = f"run its step first, deployment/{work.deployment}"
        return Result.failure([_problem(SmokeCode.NO_ARCHIVE, message, hint)])
    read = deployment_from_data(json.loads(files[0].read_text(encoding="utf-8")))
    return Result.success(read.value[1]) if read.value is not None else Result.failure(read.errors)


def _smoke(
    work: SmokeWork, built: DeploymentBuilt, temporary: Path, check: Check | None, token: CancellationToken, say: Say
) -> Result[None]:
    label = f"{work.deployment} ({built.configuration.name})"
    archive, files, out = Path(work.archives) / built.archive, temporary / "files", temporary / "out"
    for made in (files, out):
        made.mkdir()
    unpacked = extract(archive, temporary / "deployment")
    if unpacked is not None:
        return Result.failure([_problem(SmokeCode.NO_ARCHIVE, f"{label}: {unpacked}")])
    (folder,) = (temporary / "deployment").iterdir()  # its own folder, named as the archive
    for file in work.files:
        source = Path(work.project) / file
        if source.is_dir():
            shutil.copytree(source, files / source.name)
        else:
            shutil.copy2(source, files / source.name)
    system = _system(work, folder, label, token, say)
    if not system.ok:
        return system

    def said(text: str) -> str:
        for placeholder, path in ((Placeholder.FOLDER, folder), (Placeholder.FILES, files), (Placeholder.OUT, out)):
            text = text.replace(placeholder, path.as_posix())
        return text

    program = _program(folder, work.command[0])
    if program is None:
        _say_files(folder, say)
        message = f"{label}: no program {work.command[0]} in the deployment"
        return Result.failure([*system.diagnostics, _problem(SmokeCode.PROGRAM, message)])
    command = [str(program), *(said(word) for word in work.command[1:])]
    environment = clean_environment() if work.clean_environment else dict(os.environ)
    environment |= {name: said(value) for name, value in work.environment}
    ran = _run(work, command, out, environment, label, token, say)
    if isinstance(ran, Diagnostic):
        _say_files(folder, say)
        return Result.failure([*system.diagnostics, ran])
    code, output = ran
    problems: list[Diagnostic] = []
    if work.exit_code is not None and code != work.exit_code:
        problems.append(_problem(SmokeCode.EXIT_CODE, f"{label}: {_describe(code)}, expected {work.exit_code}"))
    elif check is not None and work.assessor is not None:
        run = SmokeRun(
            system=this_host(),
            configuration=built.configuration,
            exit_code=code,
            output=output,
            folder=folder,
            files=files,
            out=out,
        )
        problems += _assess(check, work.assessor, run, label)
    if problems:
        _say_files(folder, say)
        return Result.failure([*system.diagnostics, *problems])
    assessed = f", assessed by {work.assessor.function}" if work.assessor is not None else ""
    say(f"{label}: passed, {_describe(code)}{assessed}")
    return Result.success(None, system.diagnostics)


def _system(work: SmokeWork, folder: Path, label: str, token: CancellationToken, say: Say) -> Result[None]:
    """What the deployment and the test need of the system: installed on a runner, looked for here."""
    if this_host() is not Host.LINUX:
        return Result.success(None)
    needed = [SystemPackage(name, f"the deployment {work.deployment}") for name in system_requirements(folder)]
    packages = each_once((*needed, *(SystemPackage(name, "its smoke test") for name in work.apt)))
    there = installed() if packages else frozenset()
    if work.where is Where.GITHUB:
        lacking = missing(packages, there or frozenset())
        return install(lacking, token, say) if lacking else Result.success(None)
    if there is None:
        names = ", ".join(p.name for p in packages)
        message = f"{label}: cannot look for the system packages here (no dpkg); it needs Ubuntu's {names}"
        return Result.success(None, [Diagnostic.warning(SmokeCode.SYSTEM_NOT_CHECKED, message)])
    lacking = missing(packages, there)
    if not lacking:
        return Result.success(None)
    message = f"{label}: system packages not installed: {', '.join(p.describe() for p in lacking)}"
    hint = f"install them, then run again:\n\n{install_command(lacking)}\n"
    return Result.failure([_problem(SmokeCode.SYSTEM, message, hint)])


def system_requirements(folder: Path) -> tuple[str, ...]:
    """The packages of the ``apt install`` line of a deployment; no file: none."""
    file = folder / REQUIREMENTS_FILE
    lines = file.read_text(encoding="utf-8").splitlines() if file.is_file() else []
    line = next((line for line in lines if line.startswith(_APT_INSTALL)), "")
    return tuple(name for name in line.removeprefix(_APT_INSTALL).split() if is_apt_name(name))


def _program(folder: Path, name: str) -> Path | None:
    places = (folder / name, folder / f"{name}.exe") if this_host() is Host.WINDOWS else (folder / name,)
    return next((p for p in places if p.is_file()), None)


def _run(
    work: SmokeWork,
    command: Sequence[str],
    cwd: Path,
    environment: dict[str, str],
    label: str,
    token: CancellationToken,
    say: Say,
) -> tuple[int, str] | Diagnostic:
    """The exit code and the output, or why there is none."""
    lines: list[str] = []
    lock = threading.Lock()

    def on_line(line: str, _: Stream) -> None:
        with lock:
            lines.append(line)
            say(line)

    late = threading.Event()
    ending = CancellationToken()  # at the end of the time, or with the run

    def expire() -> None:
        late.set()
        ending.cancel()

    say(f"{label}: $ {shlex.join(command)}")
    timer = threading.Timer(work.timeout, expire)
    timer.daemon = True
    unregister = token.on_cancel(ending.cancel)
    timer.start()
    try:
        with _no_error_dialogs():
            outcome = run_process(command, on_line, ending, cwd=cwd, env=environment)
    except OSError as e:
        return _problem(SmokeCode.PROGRAM, f"{label}: cannot start {command[0]}: {e}")
    finally:
        timer.cancel()
        unregister()
    if isinstance(outcome, Stopped):
        if late.is_set():
            return _problem(SmokeCode.TIMEOUT, f"{label}: still running after {work.timeout:g} s, stopped")
        return _problem(SmokeCode.STOPPED, f"{label}: stopped on request")
    return outcome.code, "\n".join(lines)


def _describe(code: int) -> str:
    if code < 0 and sys.platform != "win32":
        with contextlib.suppress(ValueError):
            return f"ended by {signal.Signals(-code).name}"
    return f"exit code {code}" if code < 2**31 else f"exit code {code:#x}"  # Windows: a crash


def clean_environment() -> dict[str, str]:
    """Nothing to find libraries with: the system's folders of programs only (no ``LD_LIBRARY_PATH``, ``DYLD_*``, no
    folder of Qt); the display, the locale and, on Windows, the temporary folder of the caller."""
    if sys.platform == "win32":
        root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        kept = {name: os.environ[name] for name in ("TEMP", "TMP") if name in os.environ}
        return {"SystemRoot": root, "PATH": str(Path(root) / "System32"), **kept}
    kept = {name: os.environ[name] for name in KEPT if name in os.environ}
    return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", **kept}


@contextlib.contextmanager
def _no_error_dialogs() -> Any:
    """Windows: no dialog for the processes started meanwhile (inherited): a crash or a DLL not found ends them, instead
    of waiting for a click."""
    if sys.platform != "win32":
        yield
        return
    import ctypes  # noqa: PLC0415 - Windows only

    fail_critical, no_fault_box, no_open_box = 0x0001, 0x0002, 0x8000
    kernel = ctypes.windll.kernel32
    before = kernel.SetErrorMode(fail_critical | no_fault_box | no_open_box)
    try:
        yield
    finally:
        kernel.SetErrorMode(before)


def load_assessor(project: Path, assessor: Assessor) -> Result[Check]:
    """The function, its file read anew: a change is taken at the next run."""

    def wrong(why: str) -> Result[Check]:
        return Result.failure([_problem(SmokeCode.ASSESSOR, f"assessor {assessor.function} of {assessor.file}: {why}")])

    name = "_csorchestrator_assessor"
    spec = importlib.util.spec_from_file_location(name, project / assessor.file)
    if spec is None or spec.loader is None:
        return wrong("not a Python file")
    module: ModuleType = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look for their module there
    try:
        spec.loader.exec_module(module)
    except Exception as e:  # noqa: BLE001 - the project's code
        return wrong(f"cannot be loaded, {type(e).__name__}: {e}")
    finally:
        sys.modules.pop(name, None)
    function = getattr(module, assessor.function, None)
    return Result.success(function) if callable(function) else wrong("no such function")


def _assess(check: Check, assessor: Assessor, run: SmokeRun, label: str) -> list[Diagnostic]:
    try:
        found = check(run)
    except Exception as e:  # noqa: BLE001 - the project's code
        message = f"{label}: the assessor {assessor.function} raised {type(e).__name__}: {e}"
        return [_problem(SmokeCode.ASSESSOR, message)]
    if not isinstance(found, list | tuple) or not all(isinstance(p, str) for p in found):
        message = f"{label}: the assessor {assessor.function} returned {found!r}, not a list of texts"
        return [_problem(SmokeCode.ASSESSOR, message)]
    return [_problem(SmokeCode.ASSESSED, f"{label}: {problem}") for problem in found]


def _say_files(folder: Path, say: Say) -> None:
    files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    say(f"the files of the deployment ({len(files)}): {', '.join(files)}")


def _problem(code: SmokeCode, message: str, hint: str | None = None) -> Diagnostic:
    return Diagnostic.error(code, message, hint=hint)
