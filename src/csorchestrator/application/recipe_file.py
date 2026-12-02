"""Load a recipe from a project script: a Python file with ``create_recipe() -> Recipe``."""

import importlib.util
import traceback
import uuid
from enum import StrEnum
from pathlib import Path

from csorchestrator.api.recipe import Recipe
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result

ENTRY = "create_recipe"


class RecipeCode(StrEnum):
    NOT_FOUND = "recipe.not-found"
    RAISED = "recipe.raised"
    NO_ENTRY = "recipe.no-entry"
    NOT_A_RECIPE = "recipe.not-a-recipe"


def _error(code: RecipeCode, message: str, hint: str | None = None) -> Result[Recipe]:
    return Result.failure([Diagnostic.error(code, message, hint=hint)])


def load_recipe(path: Path) -> Result[Recipe]:
    """An error in the script is the project's, not csorchestrator's: a diagnostic with its traceback, no bug report."""
    if not path.is_file():
        return _error(RecipeCode.NOT_FOUND, f"no project script {path}")
    spec = importlib.util.spec_from_file_location(f"csorchestrator_recipe_{uuid.uuid4().hex}", path)
    if spec is None or spec.loader is None:  # pragma: no cover - a file with a .py name always has a loader
        return _error(RecipeCode.NOT_FOUND, f"{path} is not a Python file")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        entry = getattr(module, ENTRY, None)
        if not callable(entry):
            return _error(RecipeCode.NO_ENTRY, f"{path.name} has no function {ENTRY}()")
        recipe = entry()
    except Exception as e:
        return _error(RecipeCode.RAISED, f"{path.name} raised {type(e).__name__}: {e}", hint=traceback.format_exc())
    if not isinstance(recipe, Recipe):
        returned = type(recipe).__name__
        return _error(RecipeCode.NOT_A_RECIPE, f"{ENTRY}() of {path.name} returned {returned}, not a Recipe")
    return Result.success(recipe)
