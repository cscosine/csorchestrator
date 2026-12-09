"""Fake steps and their handlers for the engine's tests (the smoke project's own come in S0d)."""

import sys
import threading
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from csorchestrator.backends.local import LocalBackend, LocalContext
from csorchestrator.domain.claims import Claim, Folder
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Step


class FakeCode(StrEnum):
    FAIL = "fake.fail"


@dataclass(frozen=True, kw_only=True)
class Echo(Step):
    lines: tuple[str, ...] = ("hello",)


@dataclass(frozen=True, kw_only=True)
class Configured(Step):
    """Prints the configurations its action runs on."""

    built: tuple[Configuration, ...] = (Configuration("debug"), Configuration("release"))

    def configurations(self) -> tuple[Configuration, ...]:
        return self.built


@dataclass(frozen=True, kw_only=True)
class Fail(Step):
    pass


@dataclass(frozen=True, kw_only=True)
class Raise(Step):
    pass


@dataclass(frozen=True, kw_only=True)
class Shell(Step):
    script: str


@dataclass(frozen=True, kw_only=True)
class Unhandled(Step):
    pass


@dataclass(frozen=True, kw_only=True)
class Checkout(Step):
    """Declares its folder: the same checkout twice is done once."""

    repo: str
    folder: str

    def claims(self) -> tuple[Claim, ...]:
        return (Claim(Folder(PurePosixPath(self.folder)), f"git {self.repo}"),)


@dataclass(frozen=True, kw_only=True)
class Unpack(Step):
    """Learns its folder while running (as from a downloaded manifest): a live claim."""

    folder: str
    content: str


backend = LocalBackend("test")


@backend.handles(Echo)
def _echo(step: Echo, context: LocalContext) -> Result[None]:
    for line in step.lines:
        context.output(f"{context.action.name}: {line}")
    return Result.success(None)


@backend.handles(Configured)
def _configured(step: Configured, context: LocalContext) -> Result[None]:
    context.output(f"{context.action.name}: " + ", ".join(c.name for c in context.configurations))
    return Result.success(None)


@backend.handles(Fail)
def _fail(step: Fail, context: LocalContext) -> Result[None]:
    return Result.failure([Diagnostic.error(FakeCode.FAIL, "failed on purpose", step=step.key)])


@backend.handles(Raise)
def _raise(step: Raise, context: LocalContext) -> Result[None]:
    raise RuntimeError("boom")


@backend.handles(Shell)
def _shell(step: Shell, context: LocalContext) -> Result[None]:
    return context.run([sys.executable, "-c", step.script])


@backend.handles(Checkout)
def _checkout(step: Checkout, context: LocalContext) -> Result[None]:
    context.output(f"cloning {step.repo}")
    return Result.success(None)


@backend.handles(Unpack)
def _unpack(step: Unpack, context: LocalContext) -> Result[None]:
    context.claim(Claim(Folder(PurePosixPath(step.folder)), step.content))  # the result ignored: still a failure
    return Result.success(None)


@dataclass(frozen=True, kw_only=True)
class Meet(Step):
    """A concurrent kind: waits at ``barrier`` (by name in ``BARRIERS``) for the others of its group."""

    barrier: str
    fail: bool = False

    concurrent = True


BARRIERS: dict[str, threading.Barrier] = {}


@backend.handles(Meet)
def _meet(step: Meet, context: LocalContext) -> Result[None]:
    BARRIERS[step.barrier].wait(timeout=10)  # a timeout: they did not run at the same time
    context.output(f"{step.id} met the others")
    if step.fail:
        return Result.failure([Diagnostic.error(FakeCode.FAIL, "failed on purpose", step=step.key)])
    return Result.success(None)
