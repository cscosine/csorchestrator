"""A consumer for real: the sample of ``smokeB`` built on a clean machine against the package just made, its deployment
started on another one; what nobody declared is missing there, installed here or not."""

import io
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from csorchestrator.api.project import Project
from csorchestrator.application.cli import main
from csorchestrator.ci import clean_machine
from csorchestrator.ci.clean_machine import ubuntu_image
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import RELEASE
from csorchestrator.toolbox.smoke import output_has
from tests.application.test_smoke_builds import a_variant_here
from tests.smoke import smoke_recipe

pytestmark = [
    pytest.mark.slow,
    pytest.mark.git,  # csCMake's checkout, the tools, the packages of Ubuntu
    pytest.mark.requires("cmake", "ninja", "g++"),
    pytest.mark.skipif(sys.platform != "linux", reason="a generated workflow tries the other systems"),
]


def _tried(tmp_path: Path, name: str, *, declared: bool) -> tuple[int, str]:
    """The consumer built and its test run, after the builds and their packages: the exit code and what was said."""
    remotes, project = tmp_path / "remotes", tmp_path / name
    project.mkdir()
    p = Project("smoke", variants=(a_variant_here(),), git=remotes.as_uri(), version="1.0.0")
    cs_cmake = p.repo("csCMake", ref=smoke_recipe.CSCMAKE_REF, url=smoke_recipe.CSCMAKE_URL, depth=1)
    a, b = (
        p.repo(n, ref="main").build(cscmake.CsCMake(*cscmake.CONFIGURATIONS)).publish() for n in ("smokeA", "smokeB")
    )
    b.depends_on(a)
    sample = p.consumer("smokeSample", folder=b.folder("sample"), checkouts=[cs_cmake])
    sample.build(cscmake.CsCMake(RELEASE)).depends_on(b)
    if declared:
        sample.system(apt=["zlib1g-dev"])
    sample.deployment("sample").smoke("bin/smokeSample", assessor=output_has("sample(b(a)) 1"))
    out = io.StringIO()
    code = 0
    for profile in ("all", "smoke"):
        arguments = ["--workspace", str(tmp_path / "ws"), "run", "-p", profile]
        code = code or main(arguments, recipe=p.recipe(), script=project / "smoke.py", out=out, err=out)
    return code, out.getvalue()


@pytest.mark.skipif(shutil.which("docker") is None or ubuntu_image() is None, reason="needs Docker, on an Ubuntu")
def test_a_sample_on_clean_machines(tmp_path: Path) -> None:
    script = [sys.executable, str(smoke_recipe.HERE / "remotes.py"), "projects", str(smoke_recipe.PROJECTS)]
    subprocess.run([*script, str(tmp_path / "remotes")], check=True)
    code, said = _tried(tmp_path, "declared", declared=True)
    assert code == 0, said
    assert "smokeSample-sample (release) on a clean machine: passed" in said
    assert "smokeSample-sample (release): passed" not in said  # not here: built on a clean machine, run on another
    assert not list((tmp_path / "ws/release").rglob("*smokeSample*"))

    code, said = _tried(tmp_path, "not-declared", declared=False)
    assert code != 0 and "Could NOT find ZLIB" in said, said


def test_without_docker_here_as_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = [sys.executable, str(smoke_recipe.HERE / "remotes.py"), "projects", str(smoke_recipe.PROJECTS)]
    subprocess.run([*script, str(tmp_path / "remotes")], check=True)
    monkeypatch.setattr(clean_machine, "DOCKER", "no-docker-here")
    code, said = _tried(tmp_path, "here", declared=True)
    if "system packages not installed: zlib1g-dev" in said:
        pytest.skip("zlib1g-dev is not installed here: said")
    assert code == 0, said
    assert "built on this machine as it is, not on a clean one: no no-docker-here here" in said
    assert "smokeSample-sample (release): passed" in said
