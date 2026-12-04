"""The command line with checkouts: a recipe of two checkouts of a local bare repository."""

import io
from pathlib import Path

import pytest

from csorchestrator.application.cli import ExitCode, main
from csorchestrator.engine.profiles import LOCAL_FILE
from tests.smoke.remotes import TestRepo, git, make_test_repo

RECIPE = """
from pathlib import PurePosixPath

from csorchestrator.api.recipe import Recipe
from csorchestrator.domain.checkout import Checkout


def create_recipe() -> Recipe:
    return Recipe(
        name="two",
        steps=(
            Checkout(id="main", url={url!r}, ref="main", folder=PurePosixPath("src/main")),
            Checkout(id="dev", url={url!r}, ref="dev", folder=PurePosixPath("src/dev")),
        ),
    )
"""


class Cli:
    def __init__(self, tmp_path: Path) -> None:
        self.repo: TestRepo = make_test_repo(tmp_path / "remote")
        self.project = tmp_path / "project"
        self.project.mkdir()
        self.script = self.project / "two_project.py"
        self.script.write_text(RECIPE.format(url=self.repo.origin.as_uri()), encoding="utf-8")
        self.workspace = self.project / "_csw"
        self.out, self.err = io.StringIO(), io.StringIO()
        self.questions: list[str] = []

    def __call__(self, *argv: str) -> int:
        self.out, self.err = io.StringIO(), io.StringIO()
        return main(["--recipe", str(self.script), *argv], out=self.out, err=self.err, confirm=self._no)

    def _no(self, question: str) -> bool:
        self.questions.append(question)
        return False


@pytest.fixture
def cli(tmp_path: Path) -> Cli:
    return Cli(tmp_path)


def test_status_before_and_after_the_checkouts(cli: Cli) -> None:
    assert cli("status") == ExitCode.OK
    assert [line.split()[:4] for line in cli.out.getvalue().splitlines()] == [
        ["main", "not", "checked", "out"],
        ["dev", "not", "checked", "out"],
    ]
    assert cli("run") == ExitCode.OK
    (cli.workspace / "src" / "dev" / "STATUS.txt").write_text("mine", encoding="utf-8")
    assert cli("status") == ExitCode.OK
    main_line, dev_line = cli.out.getvalue().splitlines()
    assert main_line.startswith(f"main  branch main @ {cli.repo.tagged[:12]}  ")
    assert dev_line.startswith(f"dev   branch dev @ {cli.repo.dev[:12]}, 1 modified  ")


def test_the_run_mode_from_the_command_line(cli: Cli) -> None:
    assert cli("run") == ExitCode.OK
    (cli.workspace / "src" / "dev" / "STATUS.txt").write_text("mine", encoding="utf-8")
    assert cli("run") == ExitCode.FAILED  # update: dirty
    assert cli("run", "--mode", "keep") == ExitCode.OK and "kept as it is" in cli.out.getvalue()
    assert cli("run", "--mode", "clean") == ExitCode.INVALID  # destructive, not confirmed
    assert cli.questions == ["destructive: main (run), dev (run). Go on?"]
    assert cli("run", "--mode", "clean", "--yes") == ExitCode.OK
    assert (cli.workspace / "src" / "dev" / "STATUS.txt").read_text(encoding="utf-8") == "dev"


def test_describe_shows_the_checkouts_as_this_run_does_them(cli: Cli) -> None:
    (cli.project / LOCAL_FILE).write_text('[repos.dev]\nref = "v0.0.1"\nmode = "keep"\n', encoding="utf-8")
    assert cli("describe", "--mode", "clean") == ExitCode.OK
    text = cli.out.getvalue()
    assert "actions: run (default, destructive), status, diff, clean (destructive)" in text
    assert "@main (clean, full)" in text and "@v0.0.1 (keep, full)" in text


def test_your_own_checkout_from_the_local_file(cli: Cli, tmp_path: Path) -> None:
    mine = tmp_path / "mine"
    git(tmp_path, "clone", "--quiet", "--branch", "dev", str(cli.repo.origin), str(mine))
    (cli.project / LOCAL_FILE).write_text('[repos.main]\npath = "../mine"\n', encoding="utf-8")
    assert cli("run", "--mode", "clean", "--yes") == ExitCode.OK
    assert "your own checkout" in cli.out.getvalue() and "the recipe asks for main" in cli.out.getvalue()
    assert not (cli.workspace / "src" / "main").exists()  # nothing cloned for it
    assert cli("status") == ExitCode.OK and f"{mine} (your own)" in cli.out.getvalue()


def test_a_choice_for_no_checkout_is_reported(cli: Cli) -> None:
    (cli.project / LOCAL_FILE).write_text('[repos.typo]\nmode = "keep"\n', encoding="utf-8")
    for command in ("run", "describe", "status"):
        assert cli(command) == ExitCode.INVALID
        assert "'typo', which is not a checkout of the recipe" in cli.err.getvalue()
