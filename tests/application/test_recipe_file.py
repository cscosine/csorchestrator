from pathlib import Path

import pytest

from csorchestrator.application.recipe_file import RecipeCode, load_recipe
from csorchestrator.toolbox import cscmake
from tests.smoke import smoke_recipe

SMOKE = Path(__file__).resolve().parents[1] / "smoke" / "smoke_recipe.py"
SMOKE_STEPS = 21 + 3 * len(cscmake.default_variants(smoke_recipe.this_system()))
"""21 steps, and its three builds in each default variant of this operating system."""


def test_the_smoke_recipe_loads() -> None:
    recipe = load_recipe(SMOKE).value
    assert recipe is not None and recipe.name == "smoke" and len(recipe.steps) == SMOKE_STEPS


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("raise ValueError('at import')", RecipeCode.RAISED),
        ("def create_recipe():\n    return 1 / 0\n", RecipeCode.RAISED),
        ("x = 1\n", RecipeCode.NO_ENTRY),
        ("def create_recipe():\n    return 42\n", RecipeCode.NOT_A_RECIPE),
    ],
)
def test_a_wrong_script_is_a_diagnostic(tmp_path: Path, text: str, code: RecipeCode) -> None:
    script = tmp_path / "p_project.py"
    script.write_text(text, encoding="utf-8")
    result = load_recipe(script)
    assert [d.code for d in result.errors] == [code]


def test_the_traceback_of_a_raising_script_is_the_hint(tmp_path: Path) -> None:
    script = tmp_path / "p_project.py"
    script.write_text("def create_recipe():\n    return 1 / 0\n", encoding="utf-8")
    (error,) = load_recipe(script).errors
    assert error.hint is not None and "ZeroDivisionError" in error.hint and "p_project.py" in error.hint


def test_a_missing_script(tmp_path: Path) -> None:
    assert [d.code for d in load_recipe(tmp_path / "none.py").errors] == [RecipeCode.NOT_FOUND]
