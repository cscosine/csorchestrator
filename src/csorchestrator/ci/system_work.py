"""What a variant needs of the system, from plain values: on a developer's machine looked for (the system step of
``backends.local_system``), on a runner installed (``csorchestrator-ci system``): the packages here, the
software with its own scripts in ``ci.software_work``."""

import json
import os
import shlex
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePath
from typing import Any, assert_never

from csorchestrator.ci.software_work import clashes, install_software
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.domain.system import (
    Needed,
    NeededSoftware,
    SystemPackage,
    each_once,
    needed_from_data,
    needed_software_data,
    needed_software_from_data,
    system_file,
)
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
    """The packages ``apt`` and the ``software`` of the project, and what its providers in ``workspace`` need, for
    ``variant``."""

    variant: str
    workspace: PurePath
    apt: tuple[str, ...] = ()
    software: tuple[NeededSoftware, ...] = ()


def of_providers(workspace: Path, variant: str) -> Result[Needed]:
    """What the providers' packages of ``variant`` need (``csorchestrator-ci provide`` wrote it); no file: nothing."""
    file = workspace / system_file(variant)
    if not file.is_file():
        return Result.success(Needed())
    try:
        needed = needed_from_data(json.loads(file.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        needed = None
    if needed is None:
        message = f"cannot read what the providers' packages need of the system: {file}"
        return Result.failure([Diagnostic.error(SystemCode.DATA, message, hint="run the providers' step again")])
    return Result.success(needed)


def software_data(needed: Mapping[str, Sequence[NeededSoftware]]) -> list[dict[str, Any]]:
    """The project's own software of each variant, as plain JSON data: each once, with the variants it is for."""
    variants: dict[NeededSoftware, list[str]] = {}
    for variant, software in needed.items():
        for found in software:
            variants.setdefault(found, []).append(variant)
    return [{"variants": names, **needed_software_data(found)} for found, names in variants.items()]


def software_of(data: Any, variant: str) -> Result[tuple[NeededSoftware, ...]]:
    """That of ``variant``, from ``software_data``."""
    try:
        found = [needed_software_from_data(entry) for entry in data if variant in entry["variants"]]
    except (KeyError, TypeError):
        found = [None]
    if None in found:
        return Result.failure([Diagnostic.error(SystemCode.DATA, "not the software a project needs, with its scripts")])
    return Result.success(tuple(f for f in found if f is not None))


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
    """On a runner: what is not there installed. The providers' software first: the project's own may be built on it."""
    chain = of_providers(Path(work.workspace), work.variant)
    if chain.value is None:
        return Result.failure(chain.errors)
    needed = Needed(tuple(SystemPackage(name, THE_PROJECT) for name in work.apt)) + chain.value
    needed += Needed(software=work.software)
    problems = clashes(needed)
    if problems:
        return Result.failure(problems)
    packages = needed.apt
    wanted = missing(packages, installed() or frozenset()) if packages else ()
    for package in packages:
        say(f"{package.describe()}: {'to install' if package in wanted else 'there'}")
    if not wanted:
        say("no system package to install")
    elif not (done := install(wanted, token, say)).ok:
        return done
    return install_software(needed.software, token, say)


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
