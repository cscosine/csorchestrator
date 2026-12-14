"""The packages of the system a variant needs, from plain values: on a developer's machine looked for (``missing``, the
system step of ``backends.local_system``), on a runner installed (``csorchestrator-ci system``)."""

import json
import os
import shlex
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePath
from typing import assert_never

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.domain.system import SystemPackage, each_once, packages_from_data, system_file
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.process import Exited, Stopped, run_process
from csorchestrator.foundation.stream import Stream

THE_PROJECT = "the project"
INSTALL = ("sudo", "apt-get", "install", "-y")
QUERY = ("dpkg-query", "-W", "-f", "${db:Status-Status}\t${Package}\t${Provides}\n")


class SystemCode(StrEnum):
    MISSING = "system.missing"
    NOT_CHECKED = "system.not-checked"
    DATA = "system.data"
    INSTALL = "system.install"
    STOPPED = "system.stopped"


@dataclass(frozen=True, kw_only=True)
class SystemWork:
    """The packages ``apt`` of the project and those of its providers in ``workspace``, for ``variant``."""

    variant: str
    workspace: PurePath
    apt: tuple[str, ...] = ()


def of_providers(workspace: Path, variant: str) -> Result[tuple[SystemPackage, ...]]:
    """What the providers' packages of ``variant`` need (``csorchestrator-ci provide`` wrote it); no file: none."""
    file = workspace / system_file(variant)
    if not file.is_file():
        return Result.success(())
    try:
        packages = packages_from_data(json.loads(file.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        packages = None
    if packages is None:
        message = f"cannot read what the providers' packages need of the system: {file}"
        return Result.failure([Diagnostic.error(SystemCode.DATA, message, hint="run the providers' step again")])
    return Result.success(packages)


def installed() -> frozenset[str] | None:
    """The packages of this machine, and the names they provide (Ubuntu 24.04's ``libasound2t64`` is ``libasound2``
    too); ``None``: not a machine with dpkg."""
    if shutil.which(QUERY[0]) is None:
        return None
    asked = subprocess.run(QUERY, capture_output=True, text=True, check=False, env={**os.environ, "LC_ALL": "C"})
    if asked.returncode != 0:
        return None
    return installed_names(asked.stdout)


def installed_names(listed: str) -> frozenset[str]:
    """The names in dpkg's list (``QUERY``): of what is installed, not of what was removed and left its settings."""
    names: set[str] = set()
    for line in listed.splitlines():
        status, _, rest = line.partition("\t")
        if status == "installed":
            name, _, provides = rest.partition("\t")
            names |= {name, *(p.split()[0] for p in provides.split(",") if p.strip())}
    return frozenset(names)


def install_command(packages: Sequence[SystemPackage]) -> str:
    """To copy in a terminal."""
    return shlex.join((*INSTALL, *(p.name for p in packages)))


def missing(packages: Sequence[SystemPackage], there: frozenset[str]) -> tuple[SystemPackage, ...]:
    return tuple(p for p in each_once(packages) if p.name not in there)


def make_system(work: SystemWork, token: CancellationToken, say: Callable[[str], object]) -> Result[None]:
    """On a runner: what is not there installed, with ``sudo``."""
    chain = of_providers(Path(work.workspace), work.variant)
    if chain.value is None:
        return Result.failure(chain.errors)
    packages = each_once((*(SystemPackage(name, THE_PROJECT) for name in work.apt), *chain.value))
    wanted = missing(packages, installed() or frozenset()) if packages else ()
    for package in packages:
        say(f"{package.describe()}: {'to install' if package in wanted else 'there'}")
    if not wanted:
        say("no system package to install")
        return Result.success(None)
    return install(wanted, token, say)


def install(wanted: Sequence[SystemPackage], token: CancellationToken, say: Callable[[str], object]) -> Result[None]:
    """``apt-get install``, with ``sudo``: on a runner only."""
    names = [p.name for p in wanted]

    def on_line(line: str, _: Stream) -> None:
        say(line)

    for command in (
        ["sudo", "apt-get", "-o", "Acquire::Retries=3", "update"],
        ["sudo", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-o", "Acquire::Retries=3", "install", "-y", *names],
    ):
        say("$ " + shlex.join(command))
        try:
            outcome = run_process(command, on_line, token)
        except OSError as e:
            return _failed(SystemCode.INSTALL, f"cannot run {shlex.join(command)}: {e}")
        match outcome:
            case Stopped():
                return _failed(SystemCode.STOPPED, "stopped on request")
            case Exited(code=0):
                pass
            case Exited(code=code):
                return _failed(SystemCode.INSTALL, f"{shlex.join(command)}: exited with code {code}")
            case _:  # pragma: no cover - every outcome is matched above
                assert_never(outcome)
    return Result.success(None)


def _failed(code: SystemCode, message: str) -> Result[None]:
    return Result.failure([Diagnostic.error(code, message)])
