"""The examples of docs/user-guide.md and of the usage skill (agent-plugin): the recipes and the developer's files are
read as a user's would be."""

import io
import re
from pathlib import Path

import pytest

from csorchestrator.application.cli import ExitCode, main
from csorchestrator.engine.profiles import LOCAL_FILE

ROOT = Path(__file__).parents[2]
GUIDE = (ROOT / "docs" / "user-guide.md").read_text(encoding="utf-8")
SKILL = (ROOT / "agent-plugin" / "skills" / "csorchestrator-usage" / "SKILL.md").read_text(encoding="utf-8")

# a project with the repositories the guide's developer's files name
LIBRARIES = """\
from csorchestrator.api import DEBUG, RELEASE, CsCMake, Project, Recipe, cscmake


def create_recipe() -> Recipe:
    p = Project("libraries", variants=cscmake.default_variants(), git="https://example.com/org", version="0.5.0")
    p.repo("csCMake", ref="v1.4.0")
    core = p.repo("csCore", ref="main").build(CsCMake(DEBUG, RELEASE))
    core.depends_on(p.provider("csfoundation", version="0.5.0")["base"])
    for name in ("csLie", "csVisOpenGL"):
        p.repo(name, ref="main").build(CsCMake(DEBUG, RELEASE)).depends_on(core)
    return p.recipe()
"""


def _examples(language: str, text: str = GUIDE) -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", text, re.DOTALL)


def _describe(folder: Path, *options: str) -> str:
    (script,) = folder.glob("*_project.py")
    out, err = io.StringIO(), io.StringIO()
    code = main(["--recipe", str(script), "describe", *options], out=out, err=err)
    assert code == ExitCode.OK, err.getvalue()
    return out.getvalue()


@pytest.mark.parametrize(
    "recipe",
    [*_examples("python"), *_examples("python", SKILL)],
    ids=["a-library-alone", "an-application", "a-library-and-its-sample", "the-skill's"],
)
def test_the_recipes_shown_are_recipes(recipe: str, tmp_path: Path) -> None:
    (tmp_path / "example_project.py").write_text(recipe, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "myapp"\nversion = "0.1.0"\n', encoding="utf-8")
    assert "build/" in _describe(tmp_path)


@pytest.mark.parametrize(
    ("local", "profile", "runs"),
    list(zip(_examples("toml"), ("core", "vis"), ("build/csCore", "build/csVisOpenGL"), strict=True)),
    ids=["every-choice", "one-library"],
)
def test_the_developers_files_of_the_guide_are_read(local: str, profile: str, runs: str, tmp_path: Path) -> None:
    (tmp_path / "libraries_project.py").write_text(LIBRARIES, encoding="utf-8")
    (tmp_path / LOCAL_FILE).write_text(local, encoding="utf-8")
    assert runs in _describe(tmp_path, "-p", profile)
