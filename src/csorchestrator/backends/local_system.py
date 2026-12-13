"""The local handler of ``SystemStep``: the packages looked for, never installed (no ``sudo`` on a developer's
machine), before anything else runs: what the providers' packages need is read in their manifests. What is missing is
said for every variant of the run at once: one command to copy."""

from dataclasses import replace

from csorchestrator.backends.local import LocalContext
from csorchestrator.backends.local_provide import provide_work
from csorchestrator.ci.provide_work import system_needs
from csorchestrator.ci.system_work import SystemCode, install_command, installed, missing
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.provide_step import ProvideStep
from csorchestrator.domain.result import Result
from csorchestrator.domain.system import SystemPackage
from csorchestrator.domain.system_step import SystemStep


def run_system(step: SystemStep, context: LocalContext) -> Result[None]:
    mine = _needed(step, context)
    if mine.value is None:
        return Result.failure(replace(d, step=step.key) for d in mine.errors)
    if not mine.value:
        context.output("no system package needed")
        return Result.success(None)
    there = installed()
    if there is None:
        names = ", ".join(p.describe() for p in mine.value)
        message = f"cannot look for the system packages here (no dpkg); the builds need Ubuntu's {names}"
        return Result.success(None, [Diagnostic.warning(SystemCode.NOT_CHECKED, message, step=step.key)])
    if not missing(mine.value, there):
        for package in mine.value:
            context.output(f"{package.describe()}: there")
        return Result.success(None)
    others = [e.step for e in context.info.plan.selected if isinstance(e.step, SystemStep)]
    every = missing([p for s in (step, *others) for p in _needed(s, context).value or ()], there)
    said = ", ".join(p.describe() for p in every)
    hint = f"install them, then run again:\n\n{install_command(every)}\n"
    problem = Diagnostic.error(SystemCode.MISSING, f"system packages not installed: {said}", step=step.key, hint=hint)
    return Result.failure([problem])


def _needed(step: SystemStep, context: LocalContext) -> Result[tuple[SystemPackage, ...]]:
    """The step's own, and of the providers of its variant when the run takes them."""
    provides = [e.step for e in context.info.plan.selected if isinstance(e.step, ProvideStep)]
    provide = next((p for p in provides if p.scope == step.scope), None)
    if provide is None:
        return Result.success(step.own)
    chain = system_needs(provide_work(provide, context), context.info.token, context.output)
    return Result.success((*step.own, *chain.value)) if chain.value is not None else chain
