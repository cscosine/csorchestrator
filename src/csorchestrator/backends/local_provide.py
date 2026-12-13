"""The local handler of ``ProvideStep``: the work of ``ci.provide_work``, the developer's release folders with it."""

from dataclasses import replace

from csorchestrator.backends.local import LocalContext
from csorchestrator.ci.provide_work import ProvideWork, make_provide
from csorchestrator.domain.provide_step import ProvideStep
from csorchestrator.domain.result import Result


def provide_work(step: ProvideStep, context: LocalContext) -> ProvideWork:
    return ProvideWork(wanted=step.wanted, workspace=context.info.workspace, folders=step.folders)


def run_provide(step: ProvideStep, context: LocalContext) -> Result[None]:
    done = make_provide(provide_work(step, context), context.info.token, context.output)
    problems = [replace(d, step=step.key) for d in done.diagnostics]
    return Result.success(None, problems) if done.ok else Result.failure(problems)
