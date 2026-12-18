"""A consumer built alone: its folder copied, its workspace filled with what is named, its build where the machine is
clean (this one here, its commands a shell script; for real: ``tests/application/test_smoke_consumer.py``)."""

import contextlib
import json
import os
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from csorchestrator.ci import consumer_work as consumer
from csorchestrator.ci.archive import file_sha256, write_archive
from csorchestrator.ci.build_tools import TOOLS, build_tools
from csorchestrator.ci.clean_machine import CleanMachine, CleanNeeds, Made, NoMachine, NotReady
from csorchestrator.ci.consumer_work import (
    ConsumerCode,
    ConsumerWork,
    OwnPackage,
    make_consumer,
    windows_environment,
)
from csorchestrator.ci.pinned import Why, fetch_pinned
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.platform import Host
from csorchestrator.domain.providing import ProvidingCode
from csorchestrator.domain.release import Where
from csorchestrator.domain.result import Result
from csorchestrator.domain.system import Needed, NeededSoftware, Scripts, SystemPackage, needed_data, system_file
from csorchestrator.foundation.cancel import CancellationToken

posix = pytest.mark.skipif(sys.platform == "win32", reason="its build is a shell script")

BUILD = """
set -e
echo "in $(basename "$PWD"): $(ls -A | LC_ALL=C sort | tr '\\n' ' ')"
cat _csw/src/csCMake/cmake.txt _csw/libs/v/fmt/fmt.txt
echo "PATH=$PATH"
mkdir -p _csw/build/v/sample/release _csw/deploy/sample-Release
echo program > _csw/deploy/sample-Release/program
cat > _csw/build/v/sample/release/cs-deployments.json <<EOT
{"deployments": [{"name": "sample", "configs": ["Release"], "folders": {"Release": "$PWD/_csw/deploy/sample-Release"}}]}
EOT
"""
CLEAN = CleanMachine(
    lambda program, variables, out: ["/usr/bin/env", *(f"{k}={v}" for k, v in variables.items()), *program]
)


class Tried:
    """A project with a sample, and the packages and checkouts it names."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.project, self.workspace = tmp_path / "project", tmp_path / "project/_csw"
        self.lines, self.asked = list[str](), list[CleanNeeds]()
        self.made: Made = CLEAN
        for file, text in (
            ("sample/build.sh", BUILD),
            ("sample/.git/config", ""),
            ("sample/_csw/old", ""),
            ("_csw/src/csCMake/cmake.txt", "csCMake's\n"),
            ("_csw/src/csCMake/.git/config", ""),
            ("_csw/install/v/fmt/fmt.txt", "installed\n"),
        ):
            (self.project / file).parent.mkdir(parents=True, exist_ok=True)
            (self.project / file).write_text(text)
        monkeypatch.setattr(consumer, "clean_machine", self._machine)
        monkeypatch.setattr(consumer, "build_tools", lambda *_: ())
        self.work = ConsumerWork(
            name="fmtSample",
            variant="v",
            project="libs",
            version="1.0.0",
            source=self.project / "sample",
            checkouts=((PurePosixPath("src/csCMake"), self.workspace / "src/csCMake"),),
            packages=(OwnPackage("fmt", self.workspace / "install/v/fmt", self.workspace / "release/v/fmt"),),
            commands=(("sh", "build.sh"),),
            configurations=(Configuration("release"),),
            build=PurePosixPath("build/v/sample"),
            deployments=("sample",),
            out=self.workspace / "consumers/v/fmtSample",
            root=self.project,
            workspace=self.workspace,
            where=Where.LOCAL,
            compiler=("g++",),
            apt=("zlib1g-dev",),
        )

    @contextlib.contextmanager
    def _machine(self, host: Host, needs: CleanNeeds, token: object, say: object) -> Iterator[Made]:
        self.asked.append(needs)
        yield self.made

    def run(self, **more: Any) -> Result[None]:
        self.lines.clear()
        return make_consumer(replace(self.work, **more), CancellationToken(), self.lines.append)


@pytest.fixture
def tried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Tried:
    return Tried(tmp_path, monkeypatch)


def _codes(found: Result[None]) -> list[str]:
    return [d.code for d in found.errors]


@posix
def test_built_in_a_copy_with_what_is_named_only(tried: Tried) -> None:
    done = tried.run()
    assert done.ok and not done.diagnostics, (done.diagnostics, tried.lines)
    assert "in sample: _csw build.sh " in tried.lines  # neither its .git nor an old workspace
    assert "csCMake's" in tried.lines and "installed" in tried.lines
    (path,) = (line for line in tried.lines if line.startswith("PATH="))
    assert os.environ["PATH"] not in path
    (needs,) = tried.asked
    assert needs.apt == ("g++", "zlib1g-dev") and needs.hidden == (tried.project, tried.workspace)
    assert needs.folder.parent == needs.shared and not needs.shared.exists()  # removed at the end
    assert tried.project not in needs.shared.parents
    out = tried.workspace / "consumers/v/fmtSample/sample"
    stem = "libs-1.0.0-fmtSample-sample"
    assert {p.name for p in out.iterdir()} == {f"{stem}-release-v.tar.gz", f"{stem}-v.csOrchestratorDeployment"}


@posix
def test_the_package_is_the_one_released_when_there_is_one(tried: Tried, tmp_path: Path) -> None:
    released, other = tried.workspace / "release/v/fmt", tmp_path / "other"
    for folder in (released, other):
        folder.mkdir(parents=True)
    (other / "fmt.txt").write_text("released\n")
    write_archive(other, released / "libs-fmt.tar.gz")
    assert tried.run().ok and "released" in tried.lines
    write_archive(other, released / "libs-fmt-2.tar.gz")
    assert _codes(tried.run()) == [ConsumerCode.PACKAGE]


@posix
def test_what_is_not_there(tried: Tried) -> None:
    assert _codes(tried.run(source=tried.project / "none")) == [ConsumerCode.SOURCE]
    assert _codes(tried.run(packages=(OwnPackage("a", tried.project / "none"),))) == [ConsumerCode.PACKAGE]
    assert not tried.asked  # no machine for nothing


@posix
def test_a_build_that_fails_says_why(tried: Tried) -> None:
    (tried.project / "sample/build.sh").write_text(
        'echo "CMake Error at X.cmake (message):"; echo "  Could NOT find ZLIB (missing: ZLIB_LIBRARY)"; exit 2'
    )
    (tried.workspace / "consumers/v/fmtSample").mkdir(parents=True)
    (error,) = tried.run().errors
    assert error.code == ConsumerCode.BUILD
    assert error.message.endswith("build.sh: exit code 2; Could NOT find ZLIB (missing: ZLIB_LIBRARY)")
    (missing,) = tried.run(commands=(("no-such-program",),)).errors
    assert missing.code == ConsumerCode.BUILD


@posix
def test_no_clean_machine(tried: Tried, monkeypatch: pytest.MonkeyPatch) -> None:
    """An error on GitHub; on a developer's machine it is built there, what is declared looked for and not installed."""
    tried.made = NotReady("no network")
    assert _codes(tried.run()) == [ConsumerCode.CLEAN_MACHINE]
    tried.made = NoMachine("no docker here")
    assert _codes(tried.run(where=Where.GITHUB)) == [ConsumerCode.CLEAN_MACHINE]

    monkeypatch.setattr(consumer, "installed", lambda: frozenset({"zlib1g-dev"}))
    done = tried.run()
    assert done.ok and [d.level for d in done.diagnostics] == [Level.WARNING], done.diagnostics
    assert "built on this machine as it is, not on a clean one: no docker here" in done.diagnostics[0].message
    assert f"PATH={os.environ['PATH']}" in tried.lines

    if sys.platform == "linux":
        monkeypatch.setattr(consumer, "installed", lambda: frozenset())
        (error,) = tried.run().errors
        assert error.code == ConsumerCode.SYSTEM and "zlib1g-dev" in (error.hint or "")
    assert _codes(tried.run(apt=(), commands=(("no-such-program",),))) == [ConsumerCode.TOOLS]


@posix
def test_what_the_providers_need_of_the_system(tried: Tried, monkeypatch: pytest.MonkeyPatch) -> None:
    """Said by their manifests: the packages installed, a software refused."""
    needed = Needed((SystemPackage("libpcre2-16-0", "qt6"),))

    def provided(work: Any, token: object, say: object) -> Result[None]:
        assert work.downloads == tried.workspace and work.workspace != tried.workspace
        file = Path(work.workspace) / system_file("v")
        file.parent.mkdir(parents=True)
        file.write_text(json.dumps(needed_data(needed)))
        return Result.success(None, [Diagnostic.warning(ProvidingCode.NOT_REACHED, "csfoundation")])

    monkeypatch.setattr(consumer, "make_provide", provided)
    done = tried.run(wanted=object())
    assert done.ok and not done.diagnostics  # a provider of the project this one does not use: nothing to say
    assert tried.asked[-1].apt == ("g++", "zlib1g-dev", "libpcre2-16-0")
    needed = Needed(software=(NeededSoftware("CUDA", "12", Host.LINUX, Scripts("true", "true"), "cv"),))
    assert _codes(tried.run(wanted=object())) == [ConsumerCode.SOFTWARE]


def test_a_windows_with_visual_studio_only() -> None:
    folders = [
        r"C:\hostedtoolcache\windows\Python\3.12\x64",
        r"C:\Program Files\Microsoft Visual Studio\2022\Enterprise\VC\Tools\bin",
        r"C:\Program Files (x86)\Windows Kits\10\bin\x64",
        r"C:\Windows\system32",
        r"C:\Strawberry\c\bin",
        r"C:\Windows",
    ]
    kept = windows_environment(
        {
            "Path": ";".join(folders),
            "SystemRoot": r"C:\Windows",
            "ProgramFiles(x86)": r"C:\Program Files (x86)",
            "INCLUDE": "i",
            "VSCMD_ARG_TGT_ARCH": "x64",
            "VCPKG_INSTALLATION_ROOT": r"C:\vcpkg",
            "OPENSSL_ROOT_DIR": r"C:\OpenSSL",
            "Qt6_DIR": "q",
        }
    )
    assert kept.pop("PATH").split(";") == [folders[1], folders[2], folders[3], folders[5]]
    assert set(kept) == {"SystemRoot", "ProgramFiles(x86)", "INCLUDE", "VSCMD_ARG_TGT_ARCH"}


def test_the_workspace_is_out_of_reach_meanwhile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(consumer, "PAUSE", 0.0)
    workspace = tmp_path / "_csw"
    workspace.mkdir()
    (workspace / "a").write_text("")
    with consumer._out_of_reach(workspace) as problem:
        assert problem is None and not workspace.exists()
    assert (workspace / "a").is_file()
    with consumer._out_of_reach(tmp_path / "none") as problem:
        assert problem is not None and "cannot rename" in problem


# --- the tools


def test_a_file_at_one_version(tmp_path: Path) -> None:
    there, file = tmp_path / "there", tmp_path / "made/file"
    there.write_text("content")
    token, lines = CancellationToken(), list[str]()
    sha256 = file_sha256(there)
    for _ in range(2):
        assert fetch_pinned(there.as_uri(), sha256, file, token, lines.append) is None
    assert len(lines) == 1  # once
    other = fetch_pinned(there.as_uri(), "0" * 64, file, token, print)
    assert other is not None and other.why is Why.ANOTHER_FILE
    nothing = fetch_pinned((tmp_path / "no").as_uri(), "0" * 64, file, token, print)
    assert nothing is not None and nothing.why is Why.NOT_DOWNLOADED


def test_no_tools_for_another_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("platform.machine", lambda: "riscv64")
    assert (
        build_tools(Host.LINUX, tmp_path, CancellationToken(), print)
        == "no CMake and Ninja for a linux machine riscv64"
    )


@pytest.mark.slow
@pytest.mark.git  # the network
@pytest.mark.parametrize("place", TOOLS, ids=lambda p: f"{p[0].value}-{p[1].name}")
def test_the_tools_of_each_system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: tuple[Host, Any]) -> None:
    """Each archive is there, the one expected, with the programs where they are looked for."""
    host, machine = place
    monkeypatch.setattr("platform.machine", lambda: machine.value[0])
    folders = build_tools(host, tmp_path, CancellationToken(), print)
    assert not isinstance(folders, str), folders
    programs = {p.stem for folder in folders for p in folder.iterdir()}
    assert {"cmake", "ctest", "ninja"} <= programs
