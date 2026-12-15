"""The local handler of ``SystemStep``: the packages and the software looked for, never installed (no ``sudo`` on a
developer's machine), before anything else runs: what the providers' packages need is read in their manifests. What is
missing is said for every variant of the run at once: one command to copy for the packages, one for each software."""

from dataclasses import replace

from csorchestrator.backends.local import LocalContext
from csorchestrator.backends.local_provide import provide_work
from csorchestrator.ci.provide_work import system_needs
from csorchestrator.ci.software_work import Looked, SoftwareCode, clashes, look, this_host, write_install
from csorchestrator.ci.system_work import SystemCode, install_command, installed, missing
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.platform import Host
from csorchestrator.domain.provide_step import ProvideStep
from csorchestrator.domain.result import Result
from csorchestrator.domain.system import Needed, NeededSoftware
from csorchestrator.domain.system_step import SystemStep
from csorchestrator.domain.workspace import STATE_FOLDER

SCRIPTS = STATE_FOLDER / "system"
"""The install scripts of what is missing, in the workspace."""


def run_system(step: SystemStep, context: LocalContext) -> Result[None]:
    found = _run(step, context)
    problems = [replace(d, step=step.key) for d in found.diagnostics]
    return Result.success(None, problems) if found.ok else Result.failure(problems)


def _run(step: SystemStep, context: LocalContext) -> Result[None]:
    mine = _needed(step, context)
    if mine.value is None:
        return Result.failure(mine.errors)
    if not mine.value:
        context.output("nothing needed of the system")
        return Result.success(None)
    clash = clashes(mine.value)
    if clash:
        return Result.failure(clash)
    machine = _Machine(context)
    lacking = machine.lacking(mine.value, say=True)
    if lacking.value is None:
        return Result.failure(lacking.diagnostics)
    if not lacking.value:
        return Result.success(None, machine.warnings)
    every = mine.value
    for entry in context.info.plan.selected:
        if isinstance(entry.step, SystemStep) and entry.step != step:
            every += _needed(entry.step, context).value or Needed()
    lacking = machine.lacking(every)
    if lacking.value is None:
        return Result.failure(lacking.diagnostics)
    return Result.failure([*machine.warnings, *machine.problems(lacking.value)])


class _Machine:
    """This machine, each thing looked for once."""

    def __init__(self, context: LocalContext) -> None:
        self._context = context
        self._looked: dict[NeededSoftware, Looked] = {}
        self.warnings: list[Diagnostic] = []

    def lacking(self, needed: Needed, *, say: bool = False) -> Result[Needed]:
        """What of ``needed`` is not there; what cannot be looked for here is a warning."""
        there = installed() if needed.apt else frozenset()
        if there is None:
            names = ", ".join(p.describe() for p in needed.apt)
            message = f"cannot look for the system packages here (no dpkg); the builds need Ubuntu's {names}"
            self._warn(SystemCode.NOT_CHECKED, message)
        packages = missing(needed.apt, there) if there is not None else ()
        software = []
        for wanted in needed.software:
            if wanted.host is not this_host():
                message = f"cannot look for {wanted.describe()} here: it is for a build on {wanted.host.value}"
                self._warn(SoftwareCode.NOT_CHECKED, message)
                continue
            if wanted not in self._looked:
                looked = look(wanted, self._context.info.token)
                if looked.value is None:
                    return Result.failure(looked.diagnostics)
                self._looked[wanted] = looked.value
            if not self._looked[wanted].there:
                software.append(wanted)
            elif say:
                self._context.output(f"{wanted.describe()}: there")
        if say and there is not None:
            for package in (p for p in needed.apt if p not in packages):
                self._context.output(f"{package.describe()}: there")
        return Result.success(Needed(packages, tuple(software)))

    def _warn(self, code: SystemCode | SoftwareCode, message: str) -> None:
        warning = Diagnostic.warning(code, message)
        if warning not in self.warnings:
            self.warnings.append(warning)

    def problems(self, lacking: Needed) -> list[Diagnostic]:
        problems = []
        if lacking.apt:
            said = ", ".join(p.describe() for p in lacking.apt)
            hint = f"install them, then run again:\n\n{install_command(lacking.apt)}\n"
            problems.append(Diagnostic.error(SystemCode.MISSING, f"system packages not installed: {said}", hint=hint))
        for software in lacking.software:
            said = self._looked[software].said
            message = f"{software.describe()} is not installed" + (f": {said}" if said else "")
            try:
                command = write_install(software, self._context.info.workspace / SCRIPTS)
            except OSError as e:
                problems.append(Diagnostic.error(SoftwareCode.MISSING, f"{message}; cannot write its script: {e}"))
                continue
            where = " in a terminal opened as administrator" if software.host is Host.WINDOWS else ""
            hint = f"read the script, run it{where}, then run again:\n\n{command}\n"
            problems.append(Diagnostic.error(SoftwareCode.MISSING, message, hint=hint))
        return problems


def _needed(step: SystemStep, context: LocalContext) -> Result[Needed]:
    """The step's own, and of the providers of its variant when the run takes them (theirs first, as on a runner)."""
    provides = [e.step for e in context.info.plan.selected if isinstance(e.step, ProvideStep)]
    provide = next((p for p in provides if p.scope == step.scope), None)
    if provide is None:
        return Result.success(step.own)
    chain = system_needs(provide_work(provide, context), context.info.token, context.output)
    if chain.value is None:
        return chain
    return Result.success(Needed(step.own.apt) + chain.value + Needed(software=step.own.software))
