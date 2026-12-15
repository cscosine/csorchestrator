"""The providers of a generated workflow: its ``csorchestrator-ci provide`` step, run in a folder as the runner's, takes
each variant's packages from the provider's release (``file://`` in place of GitHub, the same addresses)."""

import io
import os
import re
import shutil
from pathlib import Path

import pytest

from csorchestrator.api.project import Project
from csorchestrator.backends.github_workflow import FromGit
from csorchestrator.ci.command_line import PROVIDERS, main
from csorchestrator.ci.provide_work import PROVIDED
from csorchestrator.toolbox.cscmake import DEBUG, CsCMake
from tests.application.test_generated_release import _generate
from tests.backends.test_local_provide import ARM, CLANG, LINUX
from tests.backends.test_local_provide import release as release  # the fixture: libs 1.2.0


def _workflow(tmp_path: Path, host: str) -> str:
    p = Project("app", variants=(LINUX, CLANG, ARM), git="https://github.com/me")
    p.repo("csCMake", ref="v1.4.0")
    p.repo("core", ref="main").build(CsCMake(DEBUG)).depends_on(p.provider("libs", version="1.2.0")["fmt"])
    generated = _generate(tmp_path, p.recipe(csorchestrator=FromGit("next")), "1.0.0.dev0")
    assert generated.value is not None, generated.diagnostics
    return generated.value.replace('https://github.com/me"', f'{host}"')


def test_the_packages_of_a_generated_workflow(release: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shutil.copytree(release, tmp_path / "me/libs/releases/download/v1.2.0")
    text = _workflow(tmp_path, (tmp_path / "me").as_uri())
    steps = text.split("\n      - ")
    names = [m[1] for s in steps if (m := re.match(r'name: "?(.*?)"?$', s, re.MULTILINE))]
    assert names == [
        "Checkout csCMake (v1.4.0)",
        "Checkout core (main)",
        "Set up Python",
        "Install csorchestrator (next)",
        "Download packages of libs 1.2.0",  # before the builds that use them
        "Install what the builds need of the system",
        "core: configure debug (single-config)",
        "core: build debug",
        "core: install debug",
        "core: test debug",
    ]
    (step,) = [s for s in steps if "csorchestrator-ci provide" in s]
    assert "if:" not in step  # one for every variant
    data = re.search(rf"{PROVIDERS}: \|\n((?: {{12}}.*\n)+)", step)
    assert data is not None and all(f'"{v.name}": ' in data[1] for v in (LINUX, CLANG, ARM))
    monkeypatch.setenv(PROVIDERS, data[1])

    def run(variant: str) -> tuple[int, str]:
        runner = tmp_path / variant
        runner.mkdir()
        monkeypatch.chdir(runner)
        out = io.StringIO()
        return main(["provide", "--variant", variant, "--workspace", "_csw"], out=out, err=out), out.getvalue()

    assert '"csorchestrator-ci provide --variant ${{ matrix.variant }} --workspace _csw"' in step
    code, said = run(LINUX.name)
    assert code == 0 and "(this variant), from the recipe" in said, said
    assert Path(f"_csw/libs/{LINUX.name}/fmt/{PROVIDED}").is_file()
    code, said = run(CLANG.name)
    assert code == 0 and "the most compatible: another compiler" in said, said
    code, said = run(ARM.name)  # none fits: the job fails there
    assert code == 1 and "has no variant that fits" in said and not os.path.exists("_csw/libs")
