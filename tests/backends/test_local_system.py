"""The system step, on a developer's machine and on a runner, with a ``dpkg-query`` and a ``sudo`` of this test."""

import io
import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from csorchestrator.api.project import Project
from csorchestrator.backends.github_workflow import FromGit
from csorchestrator.ci.command_line import main
from csorchestrator.ci.provide_work import ProvideCode
from csorchestrator.ci.system_work import SystemCode, installed_names
from csorchestrator.domain.events import RunFinished, Status, StepFinished, StepOutput
from csorchestrator.domain.package import Package, Published
from csorchestrator.domain.platform import Compiler
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.provide_step import ProvideStep
from csorchestrator.domain.providing import ProviderRequest
from csorchestrator.domain.release import manifest_data, manifest_file_name
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.system import Needed, On, SystemNeed, SystemPackage, system_file
from csorchestrator.domain.system_step import SystemStep
from csorchestrator.toolbox.cscmake import DEBUG, CsCMake
from tests.application.test_generated_release import _generate
from tests.backends.test_local_provide import CLANG, LINUX, _execute
from tests.domain.test_providing import _manifest

POSIX = pytest.mark.skipif(sys.platform == "win32", reason="shell scripts in place of dpkg-query and sudo")
OMP = SystemPackage("libomp-dev", "csCore")


def test_the_names_dpkg_lists() -> None:
    """What is provided under another name counts; what was removed with its settings left does not."""
    listed = (
        "installed\tlibasound2t64\tlibasound2 (= 1.2.11), libasound2-x\nconfig-files\tgperf\t\ninstalled\tzlib1g\t\n"
    )
    assert installed_names(listed) == {"libasound2t64", "libasound2", "libasound2-x", "zlib1g"}


def _machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *there: str, exit_code: int = 0) -> Path:
    """A machine with ``there`` installed; the file its ``sudo`` writes its commands in."""
    tools, asked = tmp_path / "bin", tmp_path / "sudo.txt"
    tools.mkdir()
    (tools / "list").write_text("".join(f"installed\t{name}\t\n" for name in there))
    (tools / "dpkg-query").write_text(f'#!/bin/sh\nexec cat "{tools}/list"\n')
    (tools / "sudo").write_text(f'#!/bin/sh\necho "$@" >> "{asked}"\nexit {exit_code}\n')
    for name in ("dpkg-query", "sudo"):
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}/usr/bin{os.pathsep}/bin")
    return asked


def _needs(workspace: Path, variant: Variant, text: str) -> None:
    file = workspace / system_file(variant.name)
    file.parent.mkdir(parents=True)
    file.write_text(text)


def _step(variant: Variant, *own: SystemPackage) -> SystemStep:
    return SystemStep(id="system", scope=PerVariant(variant), own=Needed(own))


@POSIX
def test_what_is_missing_in_one_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before anything else runs, of every variant of the run, each package once; nothing installed, and of the
    provider its manifest only (its release here has no archive)."""
    asked = _machine(tmp_path, monkeypatch, "zlib1g")
    workspace = tmp_path / "ws"
    needs = (SystemNeed(("libxcb-cursor0", "zlib1g", "libomp-dev")),)
    qt = _manifest("qt", "6.11.1", (Published("qt6", Package.BINARIES, system=needs),), (CLANG,))
    (tmp_path / manifest_file_name("qt", "6.11.1")).write_text(json.dumps(manifest_data(qt)))
    provide = ProvideStep(
        id="provide",
        scope=PerVariant(CLANG),
        requests=(ProviderRequest("qt", "6.11.1", ("qt6",)),),
        system="linux",
        folders=(("qt", tmp_path),),
    )
    steps = (_step(LINUX, SystemPackage("gperf", "app")), _step(CLANG, OMP), provide)
    events = _execute(workspace, steps, ALL)
    (failed,) = [e for e in events if isinstance(e, StepFinished)]  # the first one stops the run
    (problem,) = failed.diagnostics
    assert problem.code is SystemCode.MISSING and problem.message == (
        "system packages not installed: gperf (app), libomp-dev (csCore), libxcb-cursor0 (qt6 of qt 6.11.1)"
    )
    assert problem.hint is not None
    assert "sudo apt-get install -y gperf libomp-dev libxcb-cursor0" in problem.hint.splitlines()  # alone on its line
    assert not asked.exists() and not (workspace / "libs").exists()
    missing_release = replace(provide, folders=(("qt", tmp_path / "x"),))  # said as early
    events = _execute(workspace, (_step(CLANG, OMP), missing_release), ALL)
    assert [d.code for e in events if isinstance(e, StepFinished) for d in e.diagnostics] == [ProvideCode.MANIFEST]


@POSIX
def test_what_is_there_or_not_needed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _machine(tmp_path, monkeypatch, "libomp-dev")
    events = _execute(tmp_path / "ws", (_step(LINUX), _step(CLANG, OMP)), ALL)
    assert isinstance(events[-1], RunFinished) and events[-1].status is Status.SUCCESS
    lines = [e.line for e in events if isinstance(e, StepOutput)]
    assert lines == ["nothing needed of the system", "libomp-dev (csCore): there"]


@POSIX
def test_a_machine_without_dpkg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    events = _execute(tmp_path / "ws", (_step(CLANG, OMP),), ALL)
    assert isinstance(events[-1], RunFinished) and events[-1].status is Status.SUCCESS
    assert [d.code for e in events if isinstance(e, StepFinished) for d in e.diagnostics] == [SystemCode.NOT_CHECKED]


@POSIX
def test_installed_on_a_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _machine(tmp_path, monkeypatch, "zlib1g")
    _needs(tmp_path, CLANG, '{"apt": {"libxcb-cursor0": "qt6 of qt 6.11.1", "zlib1g": "x"}}')
    command = ["system", "--workspace", str(tmp_path), "--variant"]
    out = io.StringIO()
    assert main([*command, LINUX.name, "--apt"], out=out, err=out) == 0  # ``--apt ${{ matrix.apt }}``, not set
    assert "no system package to install" in out.getvalue() and not asked.exists()
    assert main([*command, CLANG.name, "--apt", "libomp-dev"], out=out, err=out) == 0
    update, install = asked.read_text().splitlines()
    (tmp_path / system_file(CLANG.name)).write_text('{"apt": {"a;b": "x"}}')  # not names: nothing is run with them
    assert main([*command, CLANG.name], out=out, err=out) == 1 and SystemCode.DATA in out.getvalue()
    assert len(asked.read_text().splitlines()) == 2
    assert update.endswith("update") and install.endswith("install -y libomp-dev libxcb-cursor0")


@POSIX
def test_an_install_that_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _machine(tmp_path, monkeypatch, exit_code=100)
    err = io.StringIO()
    argv = ["system", "--workspace", str(tmp_path), "--variant", CLANG.name, "--apt", "libomp-dev"]
    assert main(argv, out=io.StringIO(), err=err) == 1
    assert "exited with code 100" in err.getvalue() and SystemCode.INSTALL in err.getvalue()


def test_the_step_of_a_generated_workflow(tmp_path: Path) -> None:
    """One step for every variant with the packages of its own in its matrix entry."""
    p = Project("app", variants=(LINUX, CLANG), git="https://github.com/me")
    p.repo("csCMake", ref="v1.4.0")
    core = p.repo("core", ref="main").build(CsCMake(DEBUG)).depends_on(p.provider("libs", version="1.2.0")["fmt"])
    core.system(apt=["libomp-dev", "g++"], when=On(compiler=Compiler.CLANG))
    generated = _generate(tmp_path, p.recipe(csorchestrator=FromGit("next")), "1.0.0.dev0")
    assert generated.value is not None, generated.diagnostics
    (step,) = [
        s
        for s in generated.value.split("\n      - ")
        if s.startswith("name: Install what the builds need of the system")
    ]
    assert "if:" not in step
    command = "csorchestrator-ci system --variant ${{ matrix.variant }} --workspace _csw --apt ${{ matrix.apt }}"
    assert command in step
    assert re.findall(r"apt: (.*)", generated.value) == ["libomp-dev g++"]
