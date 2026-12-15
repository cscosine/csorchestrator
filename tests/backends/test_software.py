"""The software of the system with a project's own scripts, on a runner and on a developer's machine: scripts of this
test, in the shell of the machine it runs on."""

import io
import json
import re
import shlex
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from csorchestrator.api.project import Project
from csorchestrator.backends.github_workflow import FromGit
from csorchestrator.ci import software_work
from csorchestrator.ci.command_line import SOFTWARE, main
from csorchestrator.ci.software_work import SoftwareCode, install_software, this_host
from csorchestrator.ci.system_work import SystemCode, software_data
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.events import RunFinished, Status, StepFinished, StepOutput
from csorchestrator.domain.platform import Host
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.system import Needed, NeededSoftware, Scripts, SystemSoftware, needed_data, system_file
from csorchestrator.domain.system_step import SystemStep
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.toolbox.cscmake import DEBUG, CsCMake
from tests.application.test_generated_release import _generate
from tests.backends.test_local_provide import CLANG, LINUX, _execute

WINDOWS = sys.platform == "win32"


def _scripts(folder: Path, name: str, version: str, works_at: int = 1) -> Scripts:
    """There when its file says the version; its install writes it the ``works_at``-th time it runs."""
    file, tries = folder / f"{name}.txt", folder / f"{name}.tries"
    if WINDOWS:
        return Scripts(
            check=f"""
if (!(Test-Path '{file}')) {{ Write-Output 'nothing found'; exit 1 }}
$found = (Get-Content '{file}').Trim()
Write-Output "found $found"
if ($found -ne '{version}') {{ exit 1 }}
""",
            install=f"""
Add-Content '{tries}' 'x'
if (@(Get-Content '{tries}').Count -lt {works_at}) {{ throw 'download failed' }}
Set-Content '{file}' '{version}'
""",
        )
    return Scripts(
        check=f"""
[ -f '{file}' ] || {{ echo 'nothing found'; exit 1; }}
echo "found $(cat '{file}')"
[ "$(cat '{file}')" = '{version}' ]
""",
        install=f"""
echo x >> '{tries}'
[ "$(wc -l < '{tries}')" -ge {works_at} ] || {{ echo 'download failed'; exit 7; }}
echo '{version}' > '{file}'
""",
    )


def _software(folder: Path, name: str = "CUDA", version: str = "13.3.1", works_at: int = 1) -> NeededSoftware:
    return NeededSoftware(name, version, this_host(), _scripts(folder, name, version, works_at), "opencv")


def _install(wanted: Sequence[NeededSoftware], waits: Sequence[float] = (0.01, 0.01)) -> tuple[list[str], list[str]]:
    """What was said, and the problems."""
    said: list[str] = []
    done = install_software(wanted, CancellationToken(), said.append, waits)
    return said, [d.message for d in done.diagnostics]


def test_installed_once(tmp_path: Path) -> None:
    cuda, cudnn = _software(tmp_path), _software(tmp_path, "cuDNN", "9.24.0")
    said, problems = _install([cuda, cudnn])
    assert problems == [] and said == [
        "CUDA 13.3.1 (opencv): to install: nothing found",
        "CUDA 13.3.1: installed: found 13.3.1",
        "cuDNN 9.24.0 (opencv): to install: nothing found",
        "cuDNN 9.24.0: installed: found 9.24.0",
    ]
    said, problems = _install([cuda])
    assert problems == [] and said == ["CUDA 13.3.1 (opencv): there: found 13.3.1"]


def test_another_version_is_not_it(tmp_path: Path) -> None:
    _install([_software(tmp_path, version="13.3.0")])
    said, problems = _install([_software(tmp_path)])
    assert problems == [] and said[0] == "CUDA 13.3.1 (opencv): to install: found 13.3.0"


def test_an_install_is_tried_again(tmp_path: Path) -> None:
    said, problems = _install([_software(tmp_path, works_at=3)])
    assert problems == [] and said[-1] == "CUDA 13.3.1: installed: found 13.3.1"
    assert len([line for line in said if "again in" in line]) == 2


def test_an_install_that_never_works(tmp_path: Path) -> None:
    said, (problem,) = _install([_software(tmp_path, works_at=9), _software(tmp_path, "cuDNN", "9.24.0")])
    ended = 1 if WINDOWS else 7
    assert problem == f"CUDA 13.3.1 (opencv): not installed after 3 times: its install script ended with {ended}"
    assert not any("cuDNN" in line for line in said)
    quiet = "exit 0"  # it ends well, and nothing is there
    lying = NeededSoftware("CUDA", "2", this_host(), Scripts(_scripts(tmp_path, "CUDA", "2").check, quiet), "opencv")
    _, (problem,) = _install([lying], waits=())
    assert problem.endswith("installed, and its check does not find it: nothing found")


def test_a_stop_while_it_waits(tmp_path: Path) -> None:
    token = CancellationToken()

    def say(line: str) -> None:
        if "again in" in line:
            token.cancel()

    done = install_software([_software(tmp_path, works_at=9)], token, say, (60.0,))
    assert [d.code for d in done.diagnostics] == [SoftwareCode.STOPPED]


# --- on a runner ---


def test_a_runner_installs_the_providers_and_the_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The provider's first: the project's own may be built on it. From the environment, as a workflow's step."""
    cuda, own = _software(tmp_path), _software(tmp_path, "tool", "1.0")
    file = tmp_path / system_file(LINUX.name)
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps(needed_data(Needed(software=(cuda,)))))
    data = software_data_of(own, LINUX)
    argv = ["system", "--workspace", str(tmp_path), "--variant"]
    monkeypatch.setenv(SOFTWARE, data)
    out = io.StringIO()
    assert main([*argv, LINUX.name], out=out, err=out) == 0, out.getvalue()
    installed = [line for line in out.getvalue().splitlines() if ": installed" in line]
    assert installed == ["CUDA 13.3.1: installed: found 13.3.1", "tool 1.0: installed: found 1.0"]
    out = io.StringIO()
    assert main([*argv, CLANG.name], out=out, err=out) == 0 and "tool" not in out.getvalue()  # not for this variant
    clash = software_data_of(_software(tmp_path, version="12.9"), LINUX)
    assert main([*argv, LINUX.name, "--software", clash], out=out, err=out) == 1
    assert "CUDA 13.3.1 (opencv), and CUDA 12.9 (opencv)" in out.getvalue()
    for wrong in ('[{"variants": ["' + LINUX.name + '"]}]', "[1]"):
        assert main([*argv, LINUX.name, "--software", wrong], out=out, err=out) == 1
    assert SystemCode.DATA in out.getvalue()


def software_data_of(software: NeededSoftware, variant: Variant) -> str:
    return json.dumps(software_data({variant.name: (software,)}))


def test_the_software_in_a_generated_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its scripts to be read there, line by line; the step runs them as they are written."""
    scripts = _scripts(tmp_path, "CUDA", "13.3.1")
    p = Project("app", variants=(LINUX, CLANG), git="https://github.com/me")
    p.repo("csCMake", ref="v1.4.0")
    opencv = p.repo("opencv", ref="main").build(CsCMake(DEBUG))
    opencv.system(software=[SystemSoftware("CUDA", "13.3.1", linux=scripts)])
    generated = _generate(tmp_path, p.recipe(csorchestrator=FromGit("next")), "1.0.0.dev0")
    assert generated.value is not None, generated.diagnostics
    (step,) = [s for s in generated.value.split("\n      - ") if "csorchestrator-ci system" in s]
    assert "if:" not in step and "--apt" not in step
    data = re.search(rf"{SOFTWARE}: \|\n((?: {{12}}.*\n)+)", step)
    assert data is not None
    (found,) = json.loads(data[1])
    assert found["variants"] == [LINUX.name, CLANG.name] and found["by"] == "opencv"
    assert found["install"] == scripts.install.strip().splitlines()
    if this_host() is Host.LINUX:
        monkeypatch.setenv(SOFTWARE, data[1])
        out = io.StringIO()
        argv = ["system", "--workspace", str(tmp_path), "--variant", CLANG.name]
        assert main(argv, out=out, err=out) == 0 and "CUDA 13.3.1: installed" in out.getvalue()


# --- on a developer's machine ---


def _run(workspace: Path, *software: tuple[Variant, tuple[NeededSoftware, ...]]) -> list[object]:
    steps = [SystemStep(id="system", scope=PerVariant(v), own=Needed(software=s)) for v, s in software]
    return _execute(workspace, tuple(steps), ALL)


def _problems(events: Sequence[object]) -> list[Diagnostic]:
    return [d for e in events if isinstance(e, StepFinished) for d in e.diagnostics]


def test_what_a_developer_has_to_install(tmp_path: Path) -> None:
    """Of every variant, each once; nothing installed; the command said is the one that does it."""
    workspace = tmp_path / "a workspace"
    cuda, cudnn = _software(tmp_path), _software(tmp_path, "cuDNN", "9.24.0")
    problems = _problems(_run(workspace, (LINUX, (cuda,)), (CLANG, (cuda, cudnn))))
    assert [(p.code, p.message) for p in problems] == [
        (SoftwareCode.MISSING, "CUDA 13.3.1 (opencv) is not installed: nothing found"),
        (SoftwareCode.MISSING, "cuDNN 9.24.0 (opencv) is not installed: nothing found"),
    ]
    assert not list(tmp_path.glob("*.tries"))
    for problem in problems:
        assert problem.hint is not None
        command = problem.hint.splitlines()[-1]
        subprocess.run(command if WINDOWS else shlex.split(command), check=True)
    events = _run(workspace, (LINUX, (cuda,)), (CLANG, (cuda, cudnn)))
    assert isinstance(events[-1], RunFinished) and events[-1].status is Status.SUCCESS
    said = [e.line for e in events if isinstance(e, StepOutput)]
    assert said.count("CUDA 13.3.1 (opencv): there") == 2


def test_software_of_another_system_is_not_looked_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(software_work, "run_process", None)  # nothing run
    other = Host.LINUX if WINDOWS else Host.WINDOWS
    events = _run(tmp_path, (LINUX, (NeededSoftware("CUDA", "1", other, Scripts("x", "y"), "opencv"),)))
    assert isinstance(events[-1], RunFinished) and events[-1].status is Status.SUCCESS
    assert [d.code for d in _problems(events)] == [SoftwareCode.NOT_CHECKED]


def test_two_versions_are_refused(tmp_path: Path) -> None:
    one, other = _software(tmp_path), _software(tmp_path, version="12.9")
    assert [d.code for d in _problems(_run(tmp_path, (LINUX, (one, other))))] == [SoftwareCode.CLASH]


def test_the_scripts_of_windows_are_read_by_its_powershell(tmp_path: Path) -> None:
    """Version 5 takes a file for UTF-8 only with its mark."""
    cuda = NeededSoftware("CUDA", "1", Host.WINDOWS, Scripts("x", "Write-Output 'è'"), "opencv")
    command = software_work.write_install(cuda, tmp_path / "a folder")
    file = tmp_path / "a folder" / "install-CUDA-1.ps1"
    assert command == f'powershell -NoProfile -ExecutionPolicy Bypass -File "{file}"'
    assert file.read_bytes().startswith(b"\xef\xbb\xbf") and "è" in file.read_text(encoding="utf-8-sig")
