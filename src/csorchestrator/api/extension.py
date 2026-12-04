"""Extensions: a project's own step kinds, with their handlers per backend; and the backends a command runs on.

    smoke = Extension("smoke")

    @smoke.local.handles(Sleep)
    def _sleep(step: Sleep, context: LocalContext) -> Result[None]: ...

A step kind an extension handles only locally cannot be part of a GitHub workflow: the GitHub preflight fails on it.
"""

from enum import StrEnum
from typing import Any, assert_never

from csorchestrator.backends import github, local
from csorchestrator.backends.backend import Backend, Handlers
from csorchestrator.backends.github import GitHubBackend, GitHubContext
from csorchestrator.backends.local import LocalBackend, LocalContext
from csorchestrator.domain.result import Result

CSORCHESTRATOR = "csorchestrator"
"""The owner of the built-in handlers, as the diagnostics name it."""


class Extension:
    def __init__(self, name: str) -> None:
        self.name = name
        self.local: Handlers[LocalContext] = Handlers()
        self.github: Handlers[GitHubContext] = Handlers()


class BackendKind(StrEnum):
    """The backends: the command picks one (``run``: local; the workflow generator, S7: github)."""

    LOCAL = "local"
    GITHUB = "github"


def make_backend(kind: BackendKind, extensions: tuple[Extension, ...]) -> Result[Backend[Any]]:
    """The backend with csorchestrator's handlers and those of ``extensions``; a step kind handled twice is an error."""
    match kind:
        case BackendKind.LOCAL:
            local_handlers = Handlers.combine(
                kind.value, [(CSORCHESTRATOR, local.BUILTIN), *((e.name, e.local) for e in extensions)]
            )
            if local_handlers.value is None:
                return Result.failure(local_handlers.diagnostics)
            return Result.success(LocalBackend(kind.value, local_handlers.value))
        case BackendKind.GITHUB:
            github_handlers = Handlers.combine(
                kind.value, [(CSORCHESTRATOR, github.BUILTIN), *((e.name, e.github) for e in extensions)]
            )
            if github_handlers.value is None:
                return Result.failure(github_handlers.diagnostics)
            return Result.success(GitHubBackend(kind.value, github_handlers.value))
        case _:  # pragma: no cover - mypy proves every kind is matched
            assert_never(kind)
