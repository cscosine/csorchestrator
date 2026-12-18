"""What ``csorchestrator.api`` promises to the recipes for every 1.x, in ``snapshots/public_api.txt``: rewritten with
``CSORCHESTRATOR_UPDATE_SNAPSHOTS=1 pytest tests/api/test_public.py``. A line more is an addition; a line changed or
gone is a new major version of csorchestrator."""

import inspect
import os
from collections.abc import Callable, Iterator
from enum import Enum
from pathlib import Path
from types import ModuleType

from csorchestrator import api
from csorchestrator.api.project import DeploymentOf

SNAPSHOT = Path(__file__).parent / "snapshots" / "public_api.txt"
UPDATE = "CSORCHESTRATOR_UPDATE_SNAPSHOTS"
WITH_METHODS = (api.Project, api.Repo, api.Consumer, api.Provider, DeploymentOf)
"""What a recipe calls the methods of; the others are values it makes or reads: their fields."""
MADE = (api.Repo, api.Consumer, api.Folder, api.Provider, DeploymentOf, api.Recipe, api.BuildCommand)
"""What a recipe is given, by a method or a helper: nothing is said of making one."""


def _parameters(function: Callable[..., object]) -> str:
    """Names, order and defaults (the type only, of a default that is a value with fields: it may have more)."""
    shown: list[str] = []
    for p in inspect.signature(function).parameters.values():
        if p.name == "self":
            continue
        star = "*" if p.kind is p.VAR_POSITIONAL else "**" if p.kind is p.VAR_KEYWORD else ""
        if p.kind is p.KEYWORD_ONLY and not any(s.startswith("*") for s in shown):
            shown.append("*")
        default = ""
        if p.default is not p.empty:
            plain = p.default is None or isinstance(p.default, str | int | float | tuple | Enum)
            default = f"={p.default if plain else type(p.default).__name__}"
        shown.append(star + p.name + default)
    return f"({', '.join(shown)})"


def _methods(of: type) -> Iterator[tuple[str, Callable[..., object]]]:
    return ((n, m) for n, m in inspect.getmembers(of, inspect.isfunction) if not n.startswith("_"))


def _lines(name: str, value: object) -> Iterator[str]:
    if isinstance(value, ModuleType):
        for member in value.__all__:
            function = getattr(value, member)
            yield f"{name}.{member}" + (_parameters(function) if inspect.isfunction(function) else "")
    elif isinstance(value, type) and issubclass(value, Enum):
        yield from (f"{name}.{member.name}" for member in value)
    elif isinstance(value, type):
        yield name if value in MADE or issubclass(value, Exception) else name + _parameters(value)
        if value in WITH_METHODS:
            yield from (f"{name}.{n}{_parameters(m)}" for n, m in _methods(value))
    else:
        yield f"{name} = {value}"


def test_the_public_api() -> None:
    values = {**{name: getattr(api, name) for name in api.__all__}, "Repo.deployment()": DeploymentOf}
    text = "".join(f"{line}\n" for name, value in values.items() for line in _lines(name, value))
    if os.environ.get(UPDATE):
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(text, encoding="utf-8", newline="\n")
    assert text == SNAPSHOT.read_text(encoding="utf-8")
