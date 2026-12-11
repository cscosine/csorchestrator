"""The smoke projects built for real (S2d): csCMake from GitHub, ``smokeA`` <- ``smokeB`` <- ``smokeApp`` checked out
from local bare repositories into ``<workspace>/src``, each built after the one it needs."""

import io
import subprocess
import sys
from pathlib import Path

import pytest

from csorchestrator.application.cli import main
from csorchestrator.domain.host import runnable_here
from csorchestrator.domain.scope import Variant
from csorchestrator.domain.workspace import Area
from csorchestrator.toolbox import cscmake, host_probe
from tests.smoke import smoke_recipe

pytestmark = [
    pytest.mark.slow,
    pytest.mark.git,  # csCMake's checkout
    pytest.mark.requires("cmake", "ninja", "g++"),
    pytest.mark.skipif(sys.platform != "linux", reason="the csCMake builds are tried on Linux"),
]


def _a_variant_here() -> Variant:
    """The first of the smoke builds' variants that runs on this host (a skip without one)."""
    variants = cscmake.default_variants(smoke_recipe.this_system())
    here = [v for v, why in runnable_here(variants, host_probe.probe()).items() if why is None]
    if not here:
        pytest.skip("no default variant of this system runs on this host")
    return here[0]


def test_the_smoke_projects_build_in_the_order_of_their_needs(tmp_path: Path) -> None:
    project, workspace = tmp_path / "project", tmp_path / "workspace"
    project.mkdir()
    out = io.StringIO()
    chosen = _a_variant_here()  # one, of those of this host
    variant = chosen.name
    multi_config = chosen.platform is not None and chosen.platform.generator.multi_config
    # a multi-config build configures every configuration of the project: its needs installed in each of them
    profile = "builds" if multi_config else "build-all-debug"
    code = main(
        ["--workspace", str(workspace), "run", "-p", profile, "--variant", variant],
        recipe=smoke_recipe.recipe(tmp_path / "remotes"),
        script=project / "smoke.py",
        out=out,
        err=out,
    )
    assert code == 0, out.getvalue()
    started = [line for line in out.getvalue().splitlines() if line.startswith("> build/")]
    assert [line.split()[1] for line in started] == [f"build/{name}" for name in smoke_recipe.CHAIN]
    ran_on = "debug, release, relWithDebInfo, paranoid" if multi_config else "debug"
    assert all(line.endswith(f"(run: {ran_on})") for line in started), started
    for name in smoke_recipe.CHAIN:
        built = workspace / Area.BUILD.folder / variant / name
        assert built.is_dir()
        if not multi_config:  # a folder per configuration
            assert sorted(p.name for p in built.iterdir()) == ["debug"]  # the profile's configuration only
        assert (workspace / Area.INSTALL.folder / variant / name).is_dir()
    installed = workspace / Area.INSTALL.folder / variant / "smokeApp" / "bin" / "smokeAppd"  # csCMake: debug, "d"
    ran = subprocess.run([str(installed)], capture_output=True, text=True, check=True)
    assert ran.stdout == "app(b(a))\n"
