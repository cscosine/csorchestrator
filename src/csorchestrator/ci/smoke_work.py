"""A smoke test of a deployment, from plain values: the same on a developer's machine and on a runner.

Of the archives its deployment step made, one per configuration: each extracted in a temporary folder outside the
workspace (the archive is whole, the deployment runs once moved), the program started in an empty folder with a clean
environment, then its exit code and the assessors. Every configuration runs, even after one that failed. What
the deployment needs of the system (its ``install-system-packages.sh``) is installed on a runner; on a developer's
machine it is looked for, and nothing is installed. A screen and the software OpenGL: ``_screen``, ``ci.mesa``.

Then the same again on a clean machine (``ci.clean_machine``), unless the test is not for one, whatever the first run
said: failed on both, the deployment is wrong; on the clean one only, it needs something it does not say. Without one,
an error on GitHub, a warning on a developer's machine.

A consumer's deployment (``ci.consumer_work``) was built on a clean machine already: on another one only; here when
there is none."""

import contextlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path, PurePath
from types import ModuleType
from typing import Any, assert_never

from csorchestrator.ci.archive import extract
from csorchestrator.ci.clean_machine import SCRIPT, CleanMachine, CleanNeeds, NoMachine, NotReady, clean_machine
from csorchestrator.ci.mesa import GALLIUM, OPENGL, fetch
from csorchestrator.ci.smoke import SmokeRun, file_written, opengl, output_has
from csorchestrator.ci.software_work import this_host
from csorchestrator.ci.system_work import install, install_command, installed, missing
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.platform import Host
from csorchestrator.domain.release import DEPLOYMENT_SUFFIX, DeploymentBuilt, Where, deployment_from_data
from csorchestrator.domain.result import Result
from csorchestrator.domain.smoke import (
    AnyAssessor,
    Assessor,
    FileWritten,
    OpenGL,
    OutputHas,
    Placeholder,
    assessor_files,
)
from csorchestrator.domain.system import SystemPackage, each_once, is_apt_name
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.process import Stopped, run_process
from csorchestrator.foundation.stream import Stream

README = "README.md"
"""csCMake's, in every deployment since 2.0: what it needs."""
_APT_INSTALL = re.compile(r'apt-get install .*"\$@" (?P<names>.+)')
"""The line of ``install-system-packages.sh``."""
KEPT = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "LANG", "LC_ALL")
"""Of the caller's environment, in a clean one: the display and the locale."""
XVFB, XVFB_PACKAGES = "xvfb-run", ("xvfb", "xauth")
"""The virtual X server for one program: ``-a`` takes a display that is free."""
SIGNALLED = 128
"""And the signal: the exit code a shell (``xvfb-run``) gives for a program ended by one."""
_NOT_LOADED = "error while loading shared libraries"
"""Of Linux's loader: the library that is missing is in the message of the failure."""
DLL_NOT_FOUND = 0xC0000135
"""The exit code Windows gives a program it cannot load; it does not say which DLL."""
Check = Callable[[SmokeRun], object]
Say = Callable[[str], object]


class SmokeCode(StrEnum):
    NO_ARCHIVE = "smoke.no-archive"
    PROJECT_FILE = "smoke.project-file"
    ASSESSOR = "smoke.assessor"
    SYSTEM = "smoke.system"
    SYSTEM_NOT_CHECKED = "smoke.system-not-checked"
    INSTRUCTIONS = "smoke.instructions"
    CLEAN_MACHINE = "smoke.clean-machine"
    PROGRAM = "smoke.program"
    EXIT_CODE = "smoke.exit-code"
    TIMEOUT = "smoke.timeout"
    ASSESSED = "smoke.assessed"
    DISPLAY = "smoke.display"
    STOPPED = "smoke.stopped"


@dataclass(frozen=True, kw_only=True)
class SmokeWork:
    """``command`` of ``deployment``, of its archives in ``archives``; the rest as in ``domain.smoke.SmokeTest``.
    ``project``: the folder of its files and of the assessor's. ``where``: on GitHub the system's packages are
    installed. ``here``: on this machine; ``clean``: then on a clean machine, the ``workspace`` out of its reach; not
    ``here``, and no clean machine on a developer's one: here all the same."""

    deployment: str
    command: tuple[str, ...]
    archives: PurePath
    project: PurePath
    workspace: PurePath
    where: Where
    here: bool = True
    clean: bool = False
    exit_code: int | None = 0
    timeout: float
    clean_environment: bool = True
    environment: tuple[tuple[str, str], ...] = ()
    clean_variables: tuple[tuple[str, str], ...] = ()
    """On the clean machine, beside ``environment``: those of a runner, when this machine is not one (no GPU there)."""
    files: tuple[str, ...] = ()
    apt: tuple[str, ...] = ()
    display: bool = False
    software_opengl: str | None = None
    assessors: tuple[AnyAssessor, ...] = ()


@dataclass(frozen=True, kw_only=True)
class _Ready:
    """What is the same for every configuration run here: the words before the program (its screen) and the folder of
    Mesa."""

    screen: tuple[str, ...]
    mesa: Path | None


@dataclass(frozen=True, kw_only=True)
class _Extracted:
    """A configuration of the deployment, in folders of its own."""

    configuration: Configuration
    label: str
    folder: Path
    files: Path
    out: Path


@dataclass(frozen=True, kw_only=True)
class _Machine:
    """A machine ready for the program: the command that starts it and its environment, from its words and variables.
    ``shell``: an exit code over ``SIGNALLED`` is a signal's."""

    start: Callable[[Sequence[str], Mapping[str, str]], tuple[list[str], dict[str, str]]]
    shell: bool
    mesa: Path | None = None


Machines = Callable[[_Extracted], contextlib.AbstractContextManager[Result[_Machine]]]
"""The machine for each configuration."""
Checks = tuple[tuple[AnyAssessor, Check], ...]


def make_smoke(work: SmokeWork, token: CancellationToken, say: Say) -> Result[None]:
    lacking = project_files_missing(Path(work.project), (*work.files, *assessor_files(work.assessors)))
    if lacking:
        return Result.failure(lacking)
    archives = _archives(work)
    if archives.value is None:
        return Result.failure(archives.errors)
    checks: list[tuple[AnyAssessor, Check]] = []
    for assessor in work.assessors:
        check = check_of(Path(work.project), assessor)
        if check.value is None:
            return Result.failure(check.errors)
        checks.append((assessor, check.value))
    problems = _all_here(work, archives.value, tuple(checks), token, say) if work.here else []
    if work.clean and not token.cancelled:
        on = " on a clean machine"
        there = replace(work, environment=(*work.environment, *work.clean_variables))
        found = _every(there, archives.value, tuple(checks), lambda e: _clean(work, e, token, say), on, token, say)
        problems += found
        if not work.here and any(d.code == SmokeCode.CLEAN_MACHINE and d.level is Level.WARNING for d in found):
            problems += _all_here(work, archives.value, tuple(checks), token, say)
    if token.cancelled:
        return Result.failure([_problem(SmokeCode.STOPPED, "stopped on request")])
    return Result(None, tuple(problems))  # failed when one of them is an error


def _all_here(
    work: SmokeWork, archives: Sequence[DeploymentBuilt], checks: Checks, token: CancellationToken, say: Say
) -> list[Diagnostic]:
    """Every configuration on this machine."""
    ready = _ready(work, token, say)
    if ready.value is None:
        return list(ready.errors)
    here = ready.value
    return _every(work, archives, checks, lambda e: _here(work, e, here, token, say), "", token, say)


_OF_THE_MACHINE = frozenset(
    {SmokeCode.SYSTEM, SmokeCode.SYSTEM_NOT_CHECKED, SmokeCode.INSTRUCTIONS, SmokeCode.CLEAN_MACHINE}
)
"""The same in every configuration: said once."""


def _every(
    work: SmokeWork,
    archives: Sequence[DeploymentBuilt],
    checks: Checks,
    machines: Machines,
    on: str,
    token: CancellationToken,
    say: Say,
) -> list[Diagnostic]:
    """Every configuration on its machine; ``on``: which one, for the messages."""
    problems: list[Diagnostic] = []
    for built in archives:
        label = f"{work.deployment} ({built.configuration.name}){on}"
        # a process of the deployment still there (Windows) keeps its files: not a failure of the test
        with tempfile.TemporaryDirectory(prefix="cs-smoke-", ignore_cleanup_errors=True) as temporary:
            extracted = _extract(work, built, Path(temporary).resolve(), label)
            if extracted.value is None:
                done: Result[None] = Result.failure(extracted.errors)
            else:
                with machines(extracted.value) as machine:
                    done = _smoke(work, extracted.value, machine, checks, token, say)
        problems += done.diagnostics
        if token.cancelled or any(d.code in _OF_THE_MACHINE for d in done.errors):
            break
        if any(d.code == SmokeCode.CLEAN_MACHINE for d in done.warnings):  # none here
            break
    return problems


def _ready(work: SmokeWork, token: CancellationToken, say: Say) -> Result[_Ready]:
    screen = _screen(work)
    if screen.value is None:
        return Result.failure(screen.errors)
    mesa = _mesa(work, token, say) if work.where is Where.GITHUB else Result.success(None)
    return Result(_Ready(screen=screen.value, mesa=mesa.value) if mesa.ok else None, mesa.diagnostics)


def _mesa(work: SmokeWork, token: CancellationToken, say: Say) -> Result[Path | None]:
    """The folder of Mesa, for a Windows without a GPU; ``None``: not asked for, or not Windows."""
    if work.software_opengl is None or this_host() is not Host.WINDOWS:
        return Result.success(None)
    fetched = fetch(token, say)
    return Result(fetched.value, fetched.diagnostics)


@contextlib.contextmanager
def _here(
    work: SmokeWork, extracted: _Extracted, ready: _Ready, token: CancellationToken, say: Say
) -> Iterator[Result[_Machine]]:
    """This machine."""

    def start(program: Sequence[str], variables: Mapping[str, str]) -> tuple[list[str], dict[str, str]]:
        environment = clean_environment() if work.clean_environment else dict(os.environ)
        return [*ready.screen, *program], environment | dict(variables)

    system = _system(work, extracted.folder, extracted.label, token, say)
    machine = _Machine(start=start, shell=bool(ready.screen), mesa=ready.mesa)
    yield Result(machine if system.ok else None, system.diagnostics)


@contextlib.contextmanager
def _clean(work: SmokeWork, extracted: _Extracted, token: CancellationToken, say: Say) -> Iterator[Result[_Machine]]:
    """A clean machine: with nothing of the caller's environment."""
    needs = CleanNeeds(
        folder=extracted.folder,
        shared=extracted.out.parent,
        apt=work.apt,
        display=work.display,
        hidden=(Path(work.project), Path(work.workspace)),
    )
    host = this_host()
    with clean_machine(host, needs, token, say) as made:
        match made:
            case CleanMachine(start):
                mesa = _mesa(work, token, say)

                def started(program: Sequence[str], variables: Mapping[str, str]) -> tuple[list[str], dict[str, str]]:
                    command = start(program, variables, extracted.out)
                    if host is Host.MACOS:
                        return command, clean_environment() | dict(variables)
                    return command, dict(os.environ)  # docker's: the program's variables are in its command

                machine = _Machine(start=started, shell=host is Host.LINUX, mesa=mesa.value)
                yield Result(machine if mesa.ok else None, mesa.diagnostics)
            case NotReady(why):
                yield Result.failure([_problem(SmokeCode.CLEAN_MACHINE, f"{extracted.label}: not ready: {why}")])
            case NoMachine(why):
                message = f"{extracted.label}: not run, there is none: {why}"
                if work.where is Where.GITHUB:
                    yield Result.failure([_problem(SmokeCode.CLEAN_MACHINE, message)])
                else:
                    yield Result(None, (Diagnostic.warning(SmokeCode.CLEAN_MACHINE, message),))
            case _:  # pragma: no cover - mypy proves every kind is matched
                assert_never(made)


def _screen(work: SmokeWork) -> Result[tuple[str, ...]]:
    """What to put before the program for its screen: nothing with a session's (always so on macOS and Windows)."""
    if not work.display or this_host() is not Host.LINUX:
        return Result.success(())
    if work.where is Where.GITHUB:  # installed with the system packages
        return Result.success((XVFB, "-a"))
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return Result.success(())
    here = shutil.which(XVFB)
    if here is not None:
        return Result.success((here, "-a"))
    command = install_command([SystemPackage(name, "a virtual screen") for name in XVFB_PACKAGES])
    message = f"{work.deployment}: no display in this session, and no {XVFB} for a virtual one"
    hint = f"run it in a graphical session, or install it, then run again:\n\n{command}\n"
    return Result.failure([_problem(SmokeCode.DISPLAY, message, hint)])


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


def _extract(work: SmokeWork, built: DeploymentBuilt, temporary: Path, label: str) -> Result[_Extracted]:
    files, out = temporary / "files", temporary / "out"
    for made in (files, out):
        made.mkdir()
    unpacked = extract(Path(work.archives) / built.archive, temporary / "deployment")
    if unpacked is not None:
        return Result.failure([_problem(SmokeCode.NO_ARCHIVE, f"{label}: {unpacked}")])
    (folder,) = (temporary / "deployment").iterdir()  # its own folder, named as the archive
    if this_host() is Host.LINUX and not any((folder / name).is_file() for name in (README, SCRIPT)):
        message = f"{label}: no {README} nor {SCRIPT} in the deployment: what it needs of the system is not known"
        return Result.failure([_problem(SmokeCode.INSTRUCTIONS, message, "csCMake 2.0 or later writes them")])
    for file in work.files:
        source = Path(work.project) / file
        if source.is_dir():
            shutil.copytree(source, files / source.name)
        else:
            shutil.copy2(source, files / source.name)
    return Result.success(
        _Extracted(configuration=built.configuration, label=label, folder=folder, files=files, out=out)
    )


def _smoke(
    work: SmokeWork,
    extracted: _Extracted,
    machine: Result[_Machine],
    checks: Checks,
    token: CancellationToken,
    say: Say,
) -> Result[None]:
    if machine.value is None:
        return Result(None, machine.diagnostics)
    label, folder, files, out = extracted.label, extracted.folder, extracted.files, extracted.out

    def said(text: str) -> str:
        for placeholder, path in ((Placeholder.FOLDER, folder), (Placeholder.FILES, files), (Placeholder.OUT, out)):
            text = text.replace(placeholder, path.as_posix())
        return text

    program = _program(folder, work.command[0])
    if program is None:
        _say_files(folder, say)
        message = f"{label}: no program {work.command[0]} in the deployment"
        return Result.failure([*machine.diagnostics, _problem(SmokeCode.PROGRAM, message)])
    if machine.value.mesa is not None and work.software_opengl is not None:
        _add_mesa(machine.value.mesa, program.parent, work.software_opengl, label, say)
    command, environment = machine.value.start(
        [str(program), *(said(word) for word in work.command[1:])],
        {name: said(value) for name, value in work.environment},
    )
    ran = _run(work, command, out, environment, label, token, say)
    if isinstance(ran, Diagnostic):
        _say_files(folder, say)
        return Result.failure([*machine.diagnostics, ran])
    code, output = ran
    ended = _describe(code, shell=machine.value.shell)
    problems: list[Diagnostic] = []
    if work.exit_code is not None and code != work.exit_code:
        why = "".join(f"; {line.strip()}" for line in output.splitlines() if _NOT_LOADED in line)
        problems.append(_problem(SmokeCode.EXIT_CODE, f"{label}: {ended}, expected {work.exit_code}{why}"))
    elif checks:
        run = SmokeRun(
            system=this_host(),
            configuration=extracted.configuration,
            exit_code=code,
            output=output,
            folder=folder,
            files=files,
            out=out,
        )
        problems += [p for assessor, check in checks for p in _assess(check, assessor, run, label)]
    if problems:
        _say_files(folder, say)
        return Result.failure([*machine.diagnostics, *problems])
    assessed = "; assessed: " + ", ".join(a.describe() for a in work.assessors) if work.assessors else ""
    say(f"{label}: passed, {ended}{assessed}")
    return Result.success(None, machine.diagnostics)


def _add_mesa(mesa: Path, folder: Path, library: str, label: str, say: Say) -> None:
    """Mesa's libraries next to the program, where Windows looks first; the deployment's own one is left."""
    if (folder / library).exists():
        say(f"{label}: the deployment has its own {library}")
        return
    shutil.copy2(mesa / OPENGL, folder / library)
    shutil.copy2(mesa / GALLIUM, folder / GALLIUM)
    say(f"{label}: Mesa's software OpenGL added as {library}")


def _system(work: SmokeWork, folder: Path, label: str, token: CancellationToken, say: Say) -> Result[None]:
    """What the deployment and the test need of the system: installed on a runner, looked for here."""
    if this_host() is not Host.LINUX:
        return Result.success(None)
    wanted = (*work.apt, *(XVFB_PACKAGES if work.display and work.where is Where.GITHUB else ()))
    needed = [SystemPackage(name, f"the deployment {work.deployment}") for name in system_requirements(folder)]
    packages = each_once((*needed, *(SystemPackage(name, "its smoke test") for name in wanted)))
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
    """The packages the ``install-system-packages.sh`` of a deployment installs; none: no file."""
    file = folder / SCRIPT
    found = _APT_INSTALL.search(file.read_text(encoding="utf-8")) if file.is_file() else None
    return tuple(name for name in found["names"].split() if is_apt_name(name)) if found is not None else ()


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


def _describe(code: int, *, shell: bool = False) -> str:
    if sys.platform != "win32" and (code < 0 or (shell and code > SIGNALLED)):
        with contextlib.suppress(ValueError):
            if code < 0:
                return f"ended by {signal.Signals(-code).name}"
            return f"exit code {code} ({signal.Signals(code - SIGNALLED).name})"
    if code == DLL_NOT_FOUND:
        return f"exit code {code:#x} (a DLL it needs is not there)"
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


def check_of(project: Path, assessor: AnyAssessor) -> Result[Check]:
    match assessor:
        case Assessor():
            return load_assessor(project, assessor)
        case OutputHas(text):
            return Result.success(lambda run: output_has(run, text))
        case FileWritten(name):
            return Result.success(lambda run: file_written(run, name))
        case OpenGL(major, minor):
            return Result.success(lambda run: opengl(run, major, minor))
        case _:  # pragma: no cover - mypy proves every kind is matched
            assert_never(assessor)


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


def _assess(check: Check, assessor: AnyAssessor, run: SmokeRun, label: str) -> list[Diagnostic]:
    try:
        found = check(run)
    except Exception as e:  # noqa: BLE001 - the project's code
        message = f"{label}: the assessor {assessor.describe()} raised {type(e).__name__}: {e}"
        return [_problem(SmokeCode.ASSESSOR, message)]
    if not isinstance(found, list | tuple) or not all(isinstance(p, str) for p in found):
        message = f"{label}: the assessor {assessor.describe()} returned {found!r}, not a list of texts"
        return [_problem(SmokeCode.ASSESSOR, message)]
    return [_problem(SmokeCode.ASSESSED, f"{label}: {problem}") for problem in found]


def _say_files(folder: Path, say: Say) -> None:
    files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    say(f"the files of the deployment ({len(files)}): {', '.join(files)}")


def _problem(code: SmokeCode, message: str, hint: str | None = None) -> Diagnostic:
    return Diagnostic.error(code, message, hint=hint)
