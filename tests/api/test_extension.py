import importlib
import pkgutil
from dataclasses import dataclass
from pathlib import Path

import pytest

import csorchestrator.domain
from csorchestrator.api.extension import CSORCHESTRATOR, BackendKind, Extension, make_backend
from csorchestrator.api.recipe import Recipe
from csorchestrator.application.session import Session
from csorchestrator.backends import builtin
from csorchestrator.backends.backend import BackendCode, Handlers
from csorchestrator.backends.github import GitHubBackend, GitHubContext
from csorchestrator.backends.local import LocalBackend, LocalContext
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.events import RunFinished, Status
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Step
from tests.smoke import smoke_recipe


@dataclass(frozen=True, kw_only=True)
class Mine(Step):
    pass


@dataclass(frozen=True, kw_only=True)
class MineToo(Mine):
    pass


def _ok(step: Step, context: object) -> Result[None]:
    return Result.success(None)


def test_a_backend_has_the_handlers_of_every_extension() -> None:
    one, two = Extension("one"), Extension("two")
    one.local.handles(Mine)(_ok)
    one.github.handles(Mine)(_ok)
    two.local.handles(MineToo)(_ok)  # a subclass: its own handler, not a duplicate
    local_backend = make_backend(BackendKind.LOCAL, (one, two)).value
    github_backend = make_backend(BackendKind.GITHUB, (one, two)).value
    assert isinstance(local_backend, LocalBackend) and isinstance(github_backend, GitHubBackend)
    assert (local_backend.name, github_backend.name) == ("local", "github")
    assert local_backend.handlers.step_types == {*builtin.LOCAL.step_types, Mine, MineToo}
    assert github_backend.handlers.step_types == {*builtin.GITHUB.step_types, Mine}
    assert github_backend.handler_for(MineToo(id="x")) is _ok  # the parent's GitHub handler


@pytest.mark.parametrize("kind", list(BackendKind))
def test_a_step_kind_handled_twice_is_an_error(kind: BackendKind) -> None:
    one, two = Extension("one"), Extension("two")
    for extension in (one, two):
        extension.local.handles(Mine)(_ok)
        extension.github.handles(Mine)(_ok)
    result = make_backend(kind, (one, two))
    (error,) = result.errors
    assert error.code is BackendCode.HANDLER_DUPLICATE
    assert error.message == f"Mine steps have two handlers in backend {kind.value!r}: from 'one' and from 'two'"


def test_an_extension_cannot_take_a_builtin_kind() -> None:
    builtin: Handlers[LocalContext] = Handlers()
    builtin.handles(Mine)(_ok)
    mine = Extension("mine")
    mine.local.handles(Mine)(_ok)
    result = Handlers.combine("local", [(CSORCHESTRATOR, builtin), (mine.name, mine.local)])
    assert [d.code for d in result.errors] == [BackendCode.HANDLER_DUPLICATE]


def _step_kinds(of: type[Step]) -> set[type[Step]]:
    found = set()
    for sub in of.__subclasses__():
        found |= {sub, *_step_kinds(sub)}
    return found


def test_every_builtin_step_kind_has_a_handler_in_each_backend() -> None:
    for module in pkgutil.walk_packages(csorchestrator.domain.__path__, "csorchestrator.domain."):
        importlib.import_module(module.name)
    own = {k for k in _step_kinds(Step) if k.__module__.startswith("csorchestrator.")}
    kinds = {k for k in own if not any(k in other.__bases__ for other in own)}  # not what several share
    tables: dict[str, Handlers[LocalContext] | Handlers[GitHubContext]] = {
        "local": builtin.LOCAL,
        "github": builtin.GITHUB,
    }
    assert Checkout in kinds
    assert Checkout in kinds
    missing = [
        f"{kind.__name__} in {name}"
        for kind in sorted(kinds, key=lambda k: k.__name__)
        for name, table in tables.items()
        if not set(kind.__mro__) & table.step_types
    ]
    assert missing == []


def _open(tmp_path: Path, recipe: Recipe) -> Result[Session]:
    project = tmp_path / "project"
    project.mkdir()
    return Session.open(recipe, project, tmp_path / "workspace")


def test_a_session_with_a_step_kind_handled_twice_does_not_open(tmp_path: Path) -> None:
    one, two = Extension("one"), Extension("two")
    one.local.handles(Mine)(_ok)
    two.local.handles(Mine)(_ok)
    result = _open(tmp_path, Recipe(name="twice", steps=(Mine(id="m"),), extensions=(one, two)))
    assert result.value is None and [d.code for d in result.errors] == [BackendCode.HANDLER_DUPLICATE]


def test_the_smoke_steps_run_locally_only(tmp_path: Path) -> None:
    session = _open(tmp_path, smoke_recipe.create_recipe()).value
    assert session is not None
    (tmp_path / "workspace").mkdir()
    plan = session.plan("faults").value
    assert plan is not None
    events: list[object] = []
    outcome = session.start(plan, [events.append], BackendKind.GITHUB).join()
    assert outcome.status is Status.FAILED
    missing = [(d.code, d.step) for d in outcome.diagnostics]
    assert missing == [
        (BackendCode.HANDLER_MISSING, StepKey("fault/fail")),
        (BackendCode.HANDLER_MISSING, StepKey("fault/raise")),
    ]
    assert isinstance(events[-1], RunFinished)
