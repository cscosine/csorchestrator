"""A consumer of the project's packages built as a user builds it, from plain values: the same on a developer's machine
and on a runner. Its folder is copied out of its repository, in a temporary one, and its workspace (csCMake's layout
``standalone``) filled with what the recipe names, and nothing else::

    <copy>/                          the folder, without git
      _csw/src/csCMake/              the checkouts it names, copied: the commits used
      _csw/libs/<variant>/<package>  this project's, from the archives just made; its providers', from their releases

Then it is built on a clean machine (``ci.clean_machine``) with the tools only (``ci.build_tools``, and the compiler of
the variant) and the packages of the system somebody declared. No Windows with a Visual Studio is clean: there it is
this machine, without what a runner adds to ``PATH`` and the environment, the project's workspace renamed meanwhile (a
package that says a path of the build would work otherwise). Without a clean machine: an error on GitHub; on a
developer's machine it is built there as it is, with a warning. The deployments it makes are archived for their smoke
tests, on another clean machine: what the build needed is not there."""

import contextlib
import os
import re
import shlex
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any

from csorchestrator.ci.archive import extract, write_archive
from csorchestrator.ci.build_tools import build_tools
from csorchestrator.ci.clean_machine import CleanMachine, CleanNeeds, NoMachine, NotReady, clean_machine
from csorchestrator.ci.deployment_work import DeploymentWork, make_deployment
from csorchestrator.ci.provide_work import ProvideWork, make_provide
from csorchestrator.ci.software_work import this_host
from csorchestrator.ci.system_work import install_command, installed, missing, of_providers
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Deployment
from csorchestrator.domain.platform import Host
from csorchestrator.domain.providing import ProvidingCode, Wanted
from csorchestrator.domain.release import ARCHIVE_SUFFIX, Where
from csorchestrator.domain.result import Result
from csorchestrator.domain.system import SystemPackage, each_once, not_on_a_clean_machine
from csorchestrator.domain.workspace import STANDALONE_WORKSPACE, Area
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.process import Stopped, run_process
from csorchestrator.foundation.stream import Stream

LEFT = (".git", STANDALONE_WORKSPACE, ".venv")
"""Not copied: of a developer's folder."""
LINUX_PATH = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")
MACOS_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
WINDOWS_TOOLS = ("microsoft visual studio", "windows kits", "microsoft sdks", "llvm")
"""In a folder of ``PATH``: of the compiler, its SDK or its tools."""
WINDOWS_KEPT = frozenset(
    {
        "ALLUSERSPROFILE",
        "APPDATA",
        "COMMONPROGRAMFILES",
        "COMMONPROGRAMFILES(X86)",
        "COMMONPROGRAMW6432",
        "COMSPEC",
        "DEVENVDIR",
        "EXTERNAL_INCLUDE",
        "HOMEDRIVE",
        "HOMEPATH",
        "INCLUDE",
        "LIB",
        "LIBPATH",
        "LOCALAPPDATA",
        "NUMBER_OF_PROCESSORS",
        "OS",
        "PATHEXT",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "PUBLIC",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "UCRTVERSION",
        "UNIVERSALCRTSDKDIR",
        "USERDOMAIN",
        "USERNAME",
        "USERPROFILE",
        "WINDIR",
    }
)
WINDOWS_KEPT_STARTS = ("VCIDE", "VCINSTALL", "VCTOOLS", "VS", "VISUALSTUDIO", "WINDOWSSDK", "WINDOWSLIB", "FRAMEWORK")
"""Of the environment, beside ``PATH``: Windows' own, and what a developer prompt sets."""
TRIES, PAUSE = 10, 1.0
"""To rename the workspace, and the seconds between two: a process that ends may still hold a file."""
_SAYS_WHY = (re.compile(r"could not find", re.IGNORECASE), re.compile(r"\berror\b", re.IGNORECASE))
"""A line of a failed build worth saying again, the best first."""

Say = Callable[[str], object]


class ConsumerCode(StrEnum):
    SOURCE = "consumer.source"
    PACKAGE = "consumer.package"
    SOFTWARE = "consumer.needs-software"
    TOOLS = "consumer.tools"
    CLEAN_MACHINE = "consumer.clean-machine"
    SYSTEM = "consumer.system"
    WORKSPACE = "consumer.workspace"
    BUILD = "consumer.build"
    WRITE = "consumer.write"
    STOPPED = "consumer.stopped"


@dataclass(frozen=True)
class OwnPackage:
    """A package of this project: the ``install`` folder of its build, and the folder of its archive (``None``: not made
    in this run). A headers package has an archive in one variant of each system only."""

    name: str
    install: PurePath
    released: PurePath | None = None


@dataclass(frozen=True, kw_only=True)
class ConsumerWork:
    """The consumer ``name`` in ``variant``: its folder ``source``; the ``checkouts`` (the place of each in the
    workspace, its folder); the ``packages`` of this project; the providers' ones, ``wanted`` (``folders``: the releases
    of this machine); ``apt``: the compiler (``compiler``) and what is declared; the ``commands`` of its build;
    ``build``: its build folder in its workspace, where its ``deployments`` in ``configurations`` are said. Their
    archives, named with ``project`` and ``version``, go in ``out`` (made again whole). ``root``, ``workspace``: the
    folders of the project, out of its reach."""

    name: str
    variant: str
    project: str
    version: str
    source: PurePath
    checkouts: tuple[tuple[PurePosixPath, PurePath], ...]
    packages: tuple[OwnPackage, ...]
    commands: tuple[tuple[str, ...], ...]
    configurations: tuple[Configuration, ...]
    build: PurePosixPath
    deployments: tuple[str, ...]
    out: PurePath
    root: PurePath
    workspace: PurePath
    where: Where
    compiler: tuple[str, ...] = ()
    apt: tuple[str, ...] = ()
    wanted: Wanted | None = None
    folders: tuple[tuple[str, Path], ...] = ()


@dataclass(frozen=True)
class _Builder:
    """Where it is built: the command and the environment that run some words there."""

    start: Callable[[Sequence[str]], tuple[list[str], dict[str, str]]]


def make_consumer(work: ConsumerWork, token: CancellationToken, say: Say) -> Result[None]:
    with tempfile.TemporaryDirectory(prefix="cs-consumer-", ignore_cleanup_errors=True) as made:
        temporary = Path(made).resolve()
        try:
            done = _made(work, temporary, token, say)
        except (OSError, shutil.Error) as e:
            done = _failed(ConsumerCode.WRITE, f"{work.name}: {e}")
    return _failed(ConsumerCode.STOPPED, f"{work.name}: stopped on request") if token.cancelled else done


def _made(work: ConsumerWork, temporary: Path, token: CancellationToken, say: Say) -> Result[None]:
    copy = temporary / Path(work.source).name
    prepared = _prepare(work, copy, temporary, token, say)
    if prepared.value is None:
        return Result.failure(prepared.diagnostics)
    with _machine(work, copy, temporary, prepared.value, token, say) as machine:
        notes = [*prepared.diagnostics, *machine.diagnostics]
        if machine.value is None:
            return Result.failure(notes)
        failed = _build(work, copy, machine.value, token, say)
    if failed is not None:
        return Result.failure([*notes, failed])
    out = Path(work.out)
    shutil.rmtree(out, ignore_errors=True)
    for name in work.deployments:
        archived = make_deployment(
            DeploymentWork(
                project=work.project,
                version=work.version,
                deployment=Deployment(name, work.name),
                part=work.variant,
                configurations=work.configurations,
                build=copy / STANDALONE_WORKSPACE / work.build,
                out=out / name,
            )
        )
        if archived.value is None:
            return Result.failure([*notes, *archived.errors])
        for line in archived.value:
            say(line)
    return Result.success(None, notes)


# --- its folder and its workspace


def _prepare(
    work: ConsumerWork, copy: Path, temporary: Path, token: CancellationToken, say: Say
) -> Result[tuple[SystemPackage, ...]]:
    """The packages of the system it needs."""
    for folder in (work.source, *(f for _, f in work.checkouts)):
        if not Path(folder).is_dir():
            return _failed(ConsumerCode.SOURCE, f"{work.name}: no folder {folder}", "run its checkout first")
    workspace = copy / STANDALONE_WORKSPACE
    _copied(Path(work.source), copy)
    for place, folder in work.checkouts:
        _copied(Path(folder), workspace / place)
        say(f"{STANDALONE_WORKSPACE}/{place}: {folder}")
    notes: list[Diagnostic] = []
    if work.wanted is not None:
        provide = ProvideWork(
            wanted=work.wanted, workspace=workspace, folders=work.folders, downloads=Path(work.workspace)
        )
        provided = make_provide(provide, token, say)
        # every provider of the recipe is in what is wanted, for its version: not all are this consumer's
        notes = [d for d in provided.diagnostics if d.code != ProvidingCode.NOT_REACHED]
        if not provided.ok:
            return Result.failure(notes)
    for package in work.packages:
        problem = _unpacked(work, package, workspace / Area.LIBS.value / work.variant / package.name, temporary, say)
        if problem is not None:
            return Result.failure([*notes, problem])
    theirs = of_providers(workspace, work.variant)
    if theirs.value is None:
        return Result.failure([*notes, *theirs.errors])
    if theirs.value.software:
        message = not_on_a_clean_machine(work.name, theirs.value)
        return Result.failure([*notes, _problem(ConsumerCode.SOFTWARE, message)])
    own = tuple(SystemPackage(name, work.name) for name in work.apt)
    return Result.success(each_once((*own, *theirs.value.apt)), notes)


def _copied(source: Path, target: Path) -> None:
    shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns(*LEFT))


def _unpacked(work: ConsumerWork, package: OwnPackage, target: Path, temporary: Path, say: Say) -> Diagnostic | None:
    """As a user has it: from its archive, made here of what is installed when the run made none."""
    made = Path(package.released) if package.released is not None else None
    archives = sorted(made.glob("*" + ARCHIVE_SUFFIX)) if made is not None else []
    if len(archives) > 1:
        return _problem(ConsumerCode.PACKAGE, f"{work.name}: several archives of {package.name} in {made}")
    archive = archives[0] if archives else temporary / f"{package.name}{ARCHIVE_SUFFIX}"
    if not archives:
        if not Path(package.install).is_dir():
            message = f"{work.name}: {package.name} is not installed ({package.install})"
            return _problem(ConsumerCode.PACKAGE, message, "run its build first")
        write_archive(Path(package.install), archive)
    if target.exists():
        return _problem(ConsumerCode.PACKAGE, f"{work.name}: {package.name} is a package of a provider too")
    target.mkdir(parents=True)
    wrong = extract(archive, target)
    if not archives:
        archive.unlink()
    say(f"{package.name}: {archive.name if archives else package.install}")
    return _problem(ConsumerCode.PACKAGE, f"{work.name}: {wrong}") if wrong is not None else None


# --- where it is built


@contextlib.contextmanager
def _machine(
    work: ConsumerWork,
    copy: Path,
    temporary: Path,
    needed: tuple[SystemPackage, ...],
    token: CancellationToken,
    say: Say,
) -> Iterator[Result[_Builder]]:
    host = this_host()
    if host is Host.WINDOWS:
        if work.where is Where.GITHUB:
            with _out_of_reach(Path(work.workspace)) as problem:
                yield _failed(ConsumerCode.WORKSPACE, problem) if problem else _windows(work, temporary, token, say)
        else:
            yield _as_it_is(work, needed, "there is none of Windows with Visual Studio")
        return
    needs = CleanNeeds(
        folder=copy,
        shared=temporary,
        apt=tuple(dict.fromkeys((*work.compiler, *(p.name for p in needed)))),
        hidden=(Path(work.root), Path(work.workspace)),
    )
    with clean_machine(host, needs, token, say) as made:
        match made:
            case CleanMachine(start):
                yield _tooled(work, host, copy, temporary, start, token, say)
            case NotReady(why):
                yield _failed(ConsumerCode.CLEAN_MACHINE, f"{work.name}: the clean machine is not ready: {why}")
            case NoMachine(why) if work.where is Where.GITHUB:
                yield _failed(ConsumerCode.CLEAN_MACHINE, f"{work.name}: not built, no clean machine: {why}")
            case NoMachine(why):
                yield _as_it_is(work, needed, why)


def _tooled(
    work: ConsumerWork,
    host: Host,
    copy: Path,
    temporary: Path,
    start: Callable[[Sequence[str], Mapping[str, str], Path], list[str]],
    token: CancellationToken,
    say: Say,
) -> Result[_Builder]:
    """The clean machine, with CMake and Ninja in the folder it sees."""
    tools = build_tools(host, temporary / "tools", token, say)
    if isinstance(tools, str):
        return _failed(ConsumerCode.TOOLS, f"{work.name}: {tools}")
    home = temporary / "home"
    home.mkdir()
    system = LINUX_PATH if host is Host.LINUX else MACOS_PATH
    variables = {"PATH": ":".join((*map(str, tools), *system)), "HOME": str(home)}

    def started(program: Sequence[str]) -> tuple[list[str], dict[str, str]]:
        command = start((str(_found(program[0], tools)), *program[1:]), variables, copy)
        return command, variables if host is Host.MACOS else dict(os.environ)  # docker's: ours are in its command

    return Result.success(_Builder(started))


def _windows(work: ConsumerWork, temporary: Path, token: CancellationToken, say: Say) -> Result[_Builder]:
    tools = build_tools(Host.WINDOWS, temporary / "tools", token, say)
    if isinstance(tools, str):
        return _failed(ConsumerCode.TOOLS, f"{work.name}: {tools}")
    variables = windows_environment(os.environ)
    variables["PATH"] = ";".join((*map(str, tools), variables["PATH"]))
    variables["MSBUILDDISABLENODEREUSE"] = "1"  # else its processes stay, in the folder to remove
    return Result.success(_Builder(lambda program: ([str(_found(program[0], tools)), *program[1:]], variables)))


def windows_environment(everything: Mapping[str, str]) -> dict[str, str]:
    """Of a runner's environment, what a Windows with Visual Studio only has."""
    root = next((v for k, v in everything.items() if k.upper() == "SYSTEMROOT"), r"C:\Windows")
    path = next((v for k, v in everything.items() if k.upper() == "PATH"), "")

    def system(folder: str) -> bool:
        return PureWindowsPath(folder).is_relative_to(PureWindowsPath(root))

    kept = [f for f in path.split(";") if f and (system(f) or any(tool in f.lower() for tool in WINDOWS_TOOLS))]
    said = {
        k: v for k, v in everything.items() if k.upper() in WINDOWS_KEPT or k.upper().startswith(WINDOWS_KEPT_STARTS)
    }
    return {**said, "PATH": ";".join(kept)}


@contextlib.contextmanager
def _out_of_reach(workspace: Path) -> Iterator[str | None]:
    """The project's workspace renamed; why it cannot be, else ``None``."""
    aside = workspace.with_name(f"{workspace.name}-out-of-reach")
    problem = _renamed(workspace, aside)
    if problem is not None:
        yield f"cannot rename {workspace}, out of reach of the consumer's build: {problem}"
        return
    try:
        yield None
    finally:
        back = _renamed(aside, workspace)
        if back is not None:
            raise OSError(f"cannot rename {aside} back: {back}")


def _renamed(one: Path, other: Path) -> str | None:
    for left in reversed(range(TRIES)):
        try:
            os.rename(one, other)
            return None
        except OSError as e:
            if not left:
                return str(e)
            time.sleep(PAUSE)
    return None  # pragma: no cover - TRIES is not 0


def _as_it_is(work: ConsumerWork, needed: tuple[SystemPackage, ...], why: str) -> Result[_Builder]:
    """This machine, a developer's: nothing installed on it, nor hidden."""
    warning = Diagnostic.warning(
        ConsumerCode.CLEAN_MACHINE, f"{work.name}: built on this machine as it is, not on a clean one: {why}"
    )
    there = installed() if this_host() is Host.LINUX and needed else None
    lacking = missing(needed, there) if there is not None else ()
    if lacking:
        message = f"{work.name}: system packages not installed: {', '.join(p.describe() for p in lacking)}"
        hint = f"install them, then run again:\n\n{install_command(lacking)}\n"
        return Result.failure([warning, _problem(ConsumerCode.SYSTEM, message, hint)])
    lost = next((c[0] for c in work.commands if shutil.which(c[0]) is None), None)
    if lost is not None:
        return Result.failure([warning, _problem(ConsumerCode.TOOLS, f"{work.name}: {lost} is not installed")])
    builder = _Builder(lambda program: ([shutil.which(program[0]) or program[0], *program[1:]], dict(os.environ)))
    return Result.success(builder, [warning])


def _found(program: str, tools: Sequence[Path]) -> Path:
    """By its whole path: the command that starts it looks for it with another ``PATH``."""
    name = f"{program}.exe" if sys.platform == "win32" else program
    return next((folder / name for folder in tools if (folder / name).is_file()), Path(program))


# --- its build


def _build(work: ConsumerWork, copy: Path, machine: _Builder, token: CancellationToken, say: Say) -> Diagnostic | None:
    for words in work.commands:
        lines: list[str] = []
        lock = threading.Lock()

        def on_line(line: str, _: Stream, lines: list[str] = lines, lock: threading.Lock = lock) -> None:
            with lock:
                lines.append(line)
                say(line)

        command, environment = machine.start(words)
        said = shlex.join(words)
        say(f"{work.name}: $ {said}")
        try:
            outcome = run_process(command, on_line, token, cwd=copy, env=environment)
        except OSError as e:
            return _problem(ConsumerCode.BUILD, f"{work.name}: cannot start {command[0]}: {e}")
        if isinstance(outcome, Stopped):
            return _problem(ConsumerCode.STOPPED, f"{work.name}: stopped on request")
        if outcome.code != 0:
            why = next((line.strip() for says in _SAYS_WHY for line in lines if says.search(line)), None)
            message = f"{work.name}: {said}: exit code {outcome.code}" + (f"; {why}" if why else "")
            hint = "it has only what the recipe says: the packages, and what each declares it needs of the system"
            return _problem(ConsumerCode.BUILD, message, hint)
    say(f"{work.name}: built")
    return None


def _problem(code: ConsumerCode, message: str, hint: str | None = None) -> Diagnostic:
    return Diagnostic.error(code, message, hint=hint)


def _failed(code: ConsumerCode, message: str, hint: str | None = None) -> Result[Any]:
    return Result.failure([_problem(code, message, hint)])
