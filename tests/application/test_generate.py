"""``generate github``: the workflow of a recipe's profile, compared with its snapshot (set
``CSORCHESTRATOR_UPDATE_SNAPSHOTS=1`` to rewrite it after a change meant to show there); the developer's file is not
read; one of their profiles is refused; the CLI writes ``.github/workflows/<recipe>.yml``, and with ``--check`` says
when it was out of date (the pre-commit hook of the GitHub smoke); the retry workflow beside it, or a word on one left
when the recipe turns it off."""

import io
import os
from dataclasses import replace
from pathlib import Path, PurePosixPath

from csorchestrator.api.recipe import Recipe
from csorchestrator.application.cli import ExitCode, main
from csorchestrator.application.generate import GenerateCode, generate_github
from csorchestrator.application.session import Session
from csorchestrator.backends.github_workflow import Triggers
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.cscmake_build import FromCheckout
from csorchestrator.domain.platform import Architecture, Compiler, CompilerVersion, Generator, Host, OsVersion
from csorchestrator.domain.profile import Profile, Selection, TagTarget
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE

SNAPSHOT = Path(__file__).parent / "snapshots" / "generate_github.yml"
UPDATE = "CSORCHESTRATOR_UPDATE_SNAPSHOTS"
LINUX = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
WINDOWS = cscmake.variant(
    Host.WINDOWS,
    OsVersion.WINDOWS_10,
    Architecture.X64,
    Compiler.MSVC,
    Generator.NINJA_MULTI_CONFIG,
    compiler_version=CompilerVersion.MSVC_2022,
)
CI = frozenset({"ci"})


def _recipe() -> Recipe:
    checkouts = (
        Checkout(
            id="csCMake",
            url="git@github.com:cscosine/csCMake.git",
            ref="v1.4.0-rc1",
            folder=PurePosixPath("src/csCMake"),
            depth=1,
            tags=CI,
        ),
        Checkout(
            id="fmt",
            url="https://github.com/cscosine/fmt.git",
            ref="v12.2.1-cs.2",
            folder=PurePosixPath("src/fmt"),
            tags=CI,
        ),
    )
    builds = tuple(
        cscmake.build(
            id="build/fmt",
            source=FromCheckout("fmt"),
            variant=v,
            configurations=(DEBUG, RELEASE),
            cscmake="csCMake",
            tags=CI,
        )
        for v in (WINDOWS, LINUX)
    )
    ci = Profile(name="ci", description="what CI builds", selections=(Selection(target=TagTarget("ci")),))
    triggers = Triggers(branches=("main",), schedule="0 3 * * 1")
    return Recipe(name="demo", steps=(*checkouts, *builds), profiles=(ci,), triggers=triggers)


def _session(tmp_path: Path) -> Session:
    project = tmp_path / "project"
    project.mkdir()
    (project / "cs-workspace.local.toml").write_text(
        '[repos.fmt]\nref = "my-branch"\n\n[profiles.mine]\nselect = [{ all = true }]\n', encoding="utf-8"
    )
    session = Session.open(_recipe(), project, tmp_path / "workspace").value
    assert session is not None
    return session


def test_the_workflow_of_a_profile(tmp_path: Path) -> None:
    generated = generate_github(_session(tmp_path), "ci", "1.2.3")
    assert generated.value is not None, generated.diagnostics
    if os.environ.get(UPDATE):
        SNAPSHOT.write_text(generated.value, encoding="utf-8", newline="\n")
    assert generated.value == SNAPSHOT.read_text(encoding="utf-8")
    assert "my-branch" not in generated.value  # the developer's file is not the workflow's


def test_a_profile_of_the_developer_is_refused(tmp_path: Path) -> None:
    refused = generate_github(_session(tmp_path), "mine", "1.2.3")
    assert refused.value is None and refused.diagnostics[0].code == GenerateCode.DEVELOPERS_PROFILE


def test_the_cli_writes_the_workflow_file(tmp_path: Path) -> None:
    script = tmp_path / "project" / "demo_project.py"
    script.parent.mkdir()
    script.write_text(
        "from tests.application.test_generate import _recipe\n\n\ndef create_recipe():\n    return _recipe()\n",
        encoding="utf-8",
    )
    out, err = io.StringIO(), io.StringIO()
    assert main(["--recipe", str(script), "generate", "github", "-p", "ci"], out=out, err=err) == 0, err.getvalue()
    written = script.parent / ".github" / "workflows" / "demo.yml"
    assert written.is_file() and f"wrote {written}" in out.getvalue()
    assert (
        written.read_text(encoding="utf-8").split("\n", 2)[2] == SNAPSHOT.read_text(encoding="utf-8").split("\n", 2)[2]
    )


def test_check_says_when_the_file_was_out_of_date(tmp_path: Path) -> None:
    script = tmp_path / "project" / "demo_project.py"
    script.parent.mkdir()
    script.write_text(
        "from tests.application.test_generate import _recipe\n\n\ndef create_recipe():\n    return _recipe()\n",
        encoding="utf-8",
    )
    output = tmp_path / "out.yml"
    command = ["--recipe", str(script), "generate", "github", "-p", "ci", "--check", "-o", str(output)]
    assert main(command, out=io.StringIO(), err=io.StringIO()) == ExitCode.CHANGED  # new
    out = io.StringIO()
    assert main(command, out=out, err=io.StringIO()) == ExitCode.OK and "up to date" in out.getvalue()
    output.write_text("stale", encoding="utf-8")
    err = io.StringIO()
    assert main(command, out=io.StringIO(), err=err) == ExitCode.CHANGED and "out of date" in err.getvalue()
    assert output.read_text(encoding="utf-8").startswith("# Generated by csorchestrator")


def _main(project: Path, recipe: str, *options: str) -> tuple[int, str, str]:
    script = project / "demo_project.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text(
        f"from tests.application import test_generate as t\n\n\ndef create_recipe():\n    return {recipe}\n",
        encoding="utf-8",
    )
    out, err = io.StringIO(), io.StringIO()
    code = main(["--recipe", str(script), "generate", "github", "-p", "ci", *options], out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def _without_retry() -> Recipe:
    return replace(_recipe(), retry=None)


def test_the_retry_workflow_is_written_and_checked_beside_it(tmp_path: Path) -> None:
    project = tmp_path / "project"
    assert _main(project, "t._recipe()", "--check")[0] == ExitCode.CHANGED
    workflows = project / ".github" / "workflows"
    assert sorted(p.name for p in workflows.iterdir()) == ["demo-retry.yml", "demo.yml"]
    retry = workflows / "demo-retry.yml"
    text = retry.read_text(encoding="utf-8")
    assert text.startswith("# Generated by csorchestrator") and "WORKFLOWS: demo.yml\n" in text
    assert _main(project, "t._recipe()", "--check")[0] == ExitCode.OK
    retry.write_text("stale", encoding="utf-8")  # the workflow itself up to date
    code, _, err = _main(project, "t._recipe()", "--check")
    assert code == ExitCode.CHANGED and f"{retry} was out of date" in err and retry.read_text(encoding="utf-8") == text


def test_turned_off_a_retry_workflow_left_there_is_reported(tmp_path: Path) -> None:
    project = tmp_path / "project"
    _main(project, "t._recipe()")
    retry = project / ".github" / "workflows" / "demo-retry.yml"
    code, _, err = _main(project, "t._without_retry()", "--check")
    assert code == ExitCode.CHANGED and f"{retry}: the recipe has no retry workflow any more" in err
    assert retry.is_file()  # deleting it is the developer's
    retry.write_text("name: by hand\n", encoding="utf-8")  # not csorchestrator's: nothing to say
    assert _main(project, "t._without_retry()", "--check")[0] == ExitCode.OK


def test_the_output_names_both_files_and_the_standard_output_is_the_workflow(tmp_path: Path) -> None:
    project = tmp_path / "project"
    assert _main(project, "t._recipe()", "-o", str(tmp_path / "ci.yml"))[0] == ExitCode.OK
    assert "WORKFLOWS: ci.yml\n" in (tmp_path / "ci-retry.yml").read_text(encoding="utf-8")
    code, out, _ = _main(project, "t._recipe()", "-o", "-")
    assert code == ExitCode.OK and out == (tmp_path / "ci.yml").read_text(encoding="utf-8")
