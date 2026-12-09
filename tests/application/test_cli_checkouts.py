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
    assert main_line.startswith(f"main  branch main @ {cli.repo.tagged[:12]}, no modified files  ")  # no tag fetched
    assert dev_line.startswith(f"dev   branch dev @ {cli.repo.dev[:12]}, 1 modified file  ")


def test_the_run_mode_from_the_command_line(cli: Cli) -> None:
    assert cli("run") == ExitCode.OK
    (cli.workspace / "src" / "dev" / "STATUS.txt").write_text("mine", encoding="utf-8")
    assert cli("run") == ExitCode.FAILED  # update: dirty
    assert cli("run", "--mode", "keep") == ExitCode.OK and "kept as it is" in cli.out.getvalue()
    assert cli("run", "--mode", "reset") == ExitCode.INVALID  # destructive, not confirmed
    assert cli.questions == ["destructive: main (run), dev (run). Go on?"]
    assert cli("run", "--mode", "reset", "--yes") == ExitCode.OK
    assert (cli.workspace / "src" / "dev" / "STATUS.txt").read_text(encoding="utf-8") == "dev"


def test_describe_shows_the_checkouts_as_this_run_does_them(cli: Cli) -> None:
    (cli.project / LOCAL_FILE).write_text('[repos.dev]\nref = "v0.0.1"\nmode = "keep"\n', encoding="utf-8")
    assert cli("describe", "--mode", "reset") == ExitCode.OK
    text = cli.out.getvalue()
    assert "actions: run (default, destructive), status, diff, reset (destructive), delete (destructive)" in text
    assert (
        "      ref: v0.0.1 (cs-workspace.local.toml; recipe: dev)\n      depth: the full history\n"
        "      mode: keep (cs-workspace.local.toml; recipe: update)\n"
    ) in text
    assert (
        "      mode: reset (--mode; recipe: update)\n      folder: src/main\n      on disk: not checked out\n" in text
    )
    assert "      next run: clone main, the full history\n" in text


def test_your_own_checkout_from_the_local_file(cli: Cli, tmp_path: Path) -> None:
    mine = tmp_path / "mine"
    git(tmp_path, "clone", "--quiet", "--branch", "dev", str(cli.repo.origin), str(mine))
    (cli.project / LOCAL_FILE).write_text('[repos.main]\npath = "../mine"\n', encoding="utf-8")
    assert cli("run", "--mode", "reset", "--yes") == ExitCode.OK
    assert "your own checkout" in cli.out.getvalue() and "the recipe asks for main" in cli.out.getvalue()
    assert not (cli.workspace / "src" / "main").exists()  # nothing cloned for it
    assert cli("status") == ExitCode.OK and f"{mine} (your own)" in cli.out.getvalue()


def test_a_choice_for_no_checkout_is_reported(cli: Cli) -> None:
    (cli.project / LOCAL_FILE).write_text('[repos.typo]\nmode = "keep"\n', encoding="utf-8")
    for command in ("run", "describe", "status"):
        assert cli(command) == ExitCode.INVALID
        assert "'typo', which is not a checkout of the recipe" in cli.err.getvalue()


def test_clean_src_shows_the_plan_asks_and_keeps_local_work(cli: Cli) -> None:
    assert cli("run") == ExitCode.OK
    (cli.workspace / "src" / "dev" / "STATUS.txt").write_text("mine", encoding="utf-8")
    assert cli("clean", "src", "--dry-run") == ExitCode.OK and not cli.questions
    text = cli.out.getvalue()
    assert "  src/main  " in text and "  src/dev: 1 modified or untracked file" in text
    assert cli("clean", "src") == ExitCode.INVALID and cli.questions == ["delete them?"]
    assert (cli.workspace / "src" / "main").is_dir()
    assert cli("clean", "src", "--yes") == ExitCode.OK and "1 deleted" in cli.out.getvalue()
    assert "kept" in cli.err.getvalue() and sorted(p.name for p in (cli.workspace / "src").iterdir()) == ["dev"]
    assert cli("clean", "src", "--discard", "src/dev", "--yes") == ExitCode.OK
    assert list((cli.workspace / "src").iterdir()) == []
    assert cli("clean", "src") == ExitCode.OK and "nothing to delete" in cli.out.getvalue()
    assert cli("clean", "src", "--discard", "src/nothing") == ExitCode.INVALID
    assert "clean.discard.unknown" in cli.err.getvalue()


def test_clean_all_keeps_the_history_unless_asked(cli: Cli) -> None:
    assert cli("run") == ExitCode.OK
    assert cli("clean", "all", "--yes") == ExitCode.OK and [p.name for p in cli.workspace.iterdir()] == [
        ".csorchestrator"
    ]
    assert cli("clean", "all", "--history", "--yes") == ExitCode.OK and list(cli.workspace.iterdir()) == []


def test_clean_build_install_deploy(cli: Cli) -> None:
    """csCMake's areas: each one alone, no checkout looked for in them."""
    for area in ("build", "install", "deploy"):
        (cli.workspace / area / "v1").mkdir(parents=True)
    assert cli("clean", "build", "--yes") == ExitCode.OK and "the build folders (build)" in cli.out.getvalue()
    assert list((cli.workspace / "build").iterdir()) == [] and (cli.workspace / "install" / "v1").is_dir()
    assert cli("clean", "deploy", "--yes") == ExitCode.OK and list((cli.workspace / "deploy").iterdir()) == []
