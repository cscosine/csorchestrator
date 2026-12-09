"""The smoke projects built for real (S2d): csCMake from GitHub, ``smokeA`` <- ``smokeB`` <- ``smokeApp`` checked out
from local bare repositories into ``<workspace>/src``, each built after the one it needs."""

import io
import subprocess
import sys
from pathlib import Path

import pytest

from csorchestrator.application.cli import main
from csorchestrator.domain.workspace import Area
from tests.smoke import smoke_recipe

pytestmark = [
    pytest.mark.slow,
    pytest.mark.git,  # csCMake's checkout
    pytest.mark.requires("cmake", "ninja", "g++"),
    pytest.mark.skipif(sys.platform != "linux", reason="the smoke recipe guesses the variant of other hosts (S4)"),
]


def test_the_smoke_projects_build_in_the_order_of_their_needs(tmp_path: Path) -> None:
    project, workspace = tmp_path / "project", tmp_path / "workspace"
    project.mkdir()
    out = io.StringIO()
    code = main(
        ["--workspace", str(workspace), "run", "-p", "build-all-debug"],
        recipe=smoke_recipe.recipe(tmp_path / "remotes"),
        script=project / "smoke.py",
        out=out,
        err=out,
    )
    assert code == 0, out.getvalue()
    started = [line for line in out.getvalue().splitlines() if line.startswith("> build/")]
    assert [line.split()[1] for line in started] == [f"build/{name}" for name in smoke_recipe.CHAIN]
    assert all(line.endswith("(run: debug)") for line in started)
    variant = smoke_recipe.host_variant().name
    for name in smoke_recipe.CHAIN:
        built = workspace / Area.BUILD.folder / variant / name
        assert sorted(p.name for p in built.iterdir()) == ["debug"]  # the profile's configuration only
        assert (workspace / Area.INSTALL.folder / variant / name).is_dir()
    installed = workspace / Area.INSTALL.folder / variant / "smokeApp" / "bin" / "smokeAppd"  # csCMake: debug, "d"
    ran = subprocess.run([str(installed)], capture_output=True, text=True, check=True)
    assert ran.stdout == "app(b(a))\n"
