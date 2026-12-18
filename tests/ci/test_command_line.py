"""The command of a piece of work and back: the same work; a problem said, the exit code."""

import io
import json
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from csorchestrator.ci.command_line import PROGRAM, PROVIDERS, Work, main, words, work_of
from csorchestrator.ci.consumer_work import ConsumerWork, OwnPackage
from csorchestrator.ci.deployment_work import DeploymentWork
from csorchestrator.ci.promote_work import PromoteWork, StampWork
from csorchestrator.ci.provide_work import ProvideWork
from csorchestrator.ci.release_work import PackageWork, RecordWork, ReleaseWork, ReleaseWorkCode, SourceFolder
from csorchestrator.ci.smoke_work import SmokeWork
from csorchestrator.ci.system_work import SystemWork
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.package import Deployment, Package, Published
from csorchestrator.domain.platform import Difference
from csorchestrator.domain.providing import ProviderRequest, ProvidingCode, Wanted, wanted_data
from csorchestrator.domain.release import Where, expected_release
from csorchestrator.domain.smoke import Assessor, FileWritten, OpenGL, OutputHas
from tests.backends.test_local_release import CLANG, LINUX

PUBLISHED = (
    Published("eigen3", Package.HEADERS, (), ()),
    Published("fmt", Package.BINARIES, ("eigen3",), (("tpbl", "zstd"),)),
)
EXPECTED = expected_release("libs", "1.2.0", PUBLISHED, (LINUX, CLANG), {"tpbl": "1.0.0"}).value
assert EXPECTED is not None
PACKAGE = PackageWork(
    project="libs",
    version="1.2.0",
    repo="fmt",
    part=LINUX.name,
    configurations=(Configuration("debug"), Configuration("release")),
    install=PurePosixPath("_csw/install/a folder/fmt"),
    out=PurePosixPath("_csw/release/v/fmt"),
)
RECORD = RecordWork(
    project="libs",
    version="1.2.0",
    variant=LINUX.name,
    packages=("eigen3", "fmt"),
    sources=(SourceFolder("fmt", PurePosixPath("_csw/src/fmt"), "v12"), SourceFolder("libs", PurePosixPath("."))),
    folder=PurePosixPath("_csw/release/v"),
    where=Where.GITHUB,
    cscmake="v1.4.0",
)
NOTHING = RecordWork(
    project="libs",
    version="1.2.0",
    variant="v",
    packages=(),
    sources=(),
    folder=PurePosixPath("r"),
    where=Where.LOCAL,
)
EVERY_ONE_THERE = replace(RECORD, packages=None, deployments=None, deploy=PurePosixPath("_csw/deploy/v"))
DEPLOYED = replace(RECORD, deployments=("app", "tool"))
DEPLOYMENT = DeploymentWork(
    project="libs",
    version="1.2.0",
    deployment=Deployment("app", "viewer"),
    part=LINUX.name,
    configurations=(Configuration("debug"), Configuration("release")),
    build=PurePosixPath("_csw/build/a folder/viewer"),
    out=PurePosixPath("_csw/release/v/deployments/app"),
)
REQUESTS = (
    ProviderRequest("tpbl", "1.0.0-rc1", ("fmt", "zstd")),
    ProviderRequest("qt", "6.11.1", variants=("qt-linux",)),
)
PROVIDE = ProvideWork(
    wanted=Wanted(LINUX, REQUESTS, "linux", (Difference.COMPILER,), "https://github.com/me"),
    workspace=PurePosixPath("_csw"),
)
SYSTEM = SystemWork(variant=LINUX.name, workspace=PurePosixPath("_csw"), apt=("libomp-dev", "g++"))
SMOKE = SmokeWork(
    deployment="app",
    command=("bin/app", "--smoke", "--", "{folder}/a file", "--timeout"),
    archives=PurePosixPath("_csw/release/v/deployments/app"),
    project=PurePosixPath("."),
    workspace=PurePosixPath("_csw"),
    where=Where.GITHUB,
    clean=True,
    clean_variables=(("QT_OPENGL", "a=b"),),
    exit_code=None,
    timeout=2.5,
    clean_environment=False,
    environment=(("A", "x=y"), ("B", "-1")),
    files=("tests/data",),
    apt=("xvfb", "xauth"),
    display=True,
    software_opengl="opengl32sw.dll",
    assessors=(OpenGL(3, 3), Assessor("tests/assess.py", "solved"), OutputHas("--ok = 1"), FileWritten("a b.txt")),
)
SMOKED = SmokeWork(
    deployment="app",
    command=("bin/app",),
    archives=PurePosixPath("a"),
    project=PurePosixPath("."),
    workspace=PurePosixPath("_csw"),
    where=Where.LOCAL,
    timeout=120.0,
)
RELEASE = ReleaseWork(
    expected=EXPECTED, parts=PurePosixPath("_csw/release"), out=PurePosixPath("_csw/release/l"), where=Where.GITHUB
)
STAMP = StampWork(release=PurePosixPath("r/libs-1.2.0"), version="1.2.0-rc2", out=PurePosixPath("r/candidate"))
PROMOTE = PromoteWork(
    project="libs", version="1.2.0", repository="https://github.com/org/libs", out=PurePosixPath("r/libs-1.2.0")
)
NOTES = PurePosixPath("r/notes.md")
CONSUMER = ConsumerWork(
    name="sample",
    variant=LINUX.name,
    project="libs",
    version="1.2.0",
    source=PurePosixPath("_csw/src/fmt/a sample"),
    checkouts=((PurePosixPath("src/csCMake"), PurePosixPath("_csw/src/csCMake")),),
    packages=(
        OwnPackage("fmt", PurePosixPath("_csw/install/v/fmt"), PurePosixPath("_csw/release/v/fmt")),
        OwnPackage("eigen3", PurePosixPath("_csw/install/v/eigen3")),
    ),
    commands=(("cmake", "--preset", "a b"), ("ctest", "--preset", "v")),
    configurations=(Configuration("release"),),
    build=PurePosixPath("build/v/sample"),
    deployments=("sample", "tool"),
    out=PurePosixPath("_csw/consumers/v/sample"),
    root=PurePosixPath("."),
    workspace=PurePosixPath("_csw"),
    where=Where.GITHUB,
    compiler=("g++",),
    apt=("zlib1g-dev", "libgl-dev"),
    wanted=PROVIDE.wanted,
)


@pytest.mark.parametrize(
    "work",
    [
        PROVIDE,
        SYSTEM,
        PACKAGE,
        DEPLOYMENT,
        SMOKE,
        SMOKED,
        replace(SMOKE, here=False),
        CONSUMER,
        replace(CONSUMER, deployments=(), packages=(), checkouts=(), compiler=(), apt=(), wanted=None),
        RECORD,
        DEPLOYED,
        NOTHING,
        EVERY_ONE_THERE,
        RELEASE,
        replace(STAMP, notes=NOTES, repository="https://github.com/org/libs"),
        replace(PROMOTE, notes=NOTES),
        STAMP,
        PROMOTE,
    ],
    ids=range(18),
)
def test_a_command_is_its_work(work: Work) -> None:
    program, *argv = words(work)
    assert program == PROGRAM and work_of(argv).value == work


def test_what_each_variant_takes_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """A workflow's step: the data of every variant, the same step in all; a variant takes its own."""
    other = Wanted(CLANG, (REQUESTS[0], replace(REQUESTS[1], variants=("qt-any",))), "linux", *_common())
    monkeypatch.setenv(PROVIDERS, json.dumps(wanted_data([PROVIDE.wanted, other])))
    for wanted in (PROVIDE.wanted, other):
        work = work_of(["provide", "--variant", wanted.variant.name, "--workspace", "_csw"]).value
        assert work == ProvideWork(wanted=wanted, workspace=PurePosixPath("_csw"))
    unknown = work_of(["provide", "--variant", "x", "--workspace", "_csw"])
    assert [d.code for d in unknown.diagnostics] == [ProvidingCode.DATA]
    monkeypatch.setenv(PROVIDERS, "{}")
    assert [d.code for d in work_of(["provide", "--variant", "x", "--workspace", "_csw"]).errors] == [
        ProvidingCode.DATA
    ]
    monkeypatch.delenv(PROVIDERS)
    with pytest.raises(SystemExit):
        work_of(["provide", "--variant", "x", "--workspace", "_csw"])


def _common() -> tuple[tuple[Difference, ...], str | None]:
    return PROVIDE.wanted.avoid, PROVIDE.wanted.host


def test_a_problem_is_said(tmp_path: Path) -> None:
    err = io.StringIO()
    argv = ["release", "--where", "github", "--parts", str(tmp_path), "--out", str(tmp_path / "o"), "--expected"]
    assert main([*argv, "{}"], out=io.StringIO(), err=err) == 1 and "packages is not" in err.getvalue()
    assert main([*argv, words(RELEASE)[-1]], out=io.StringIO(), err=err) == 1
    assert ReleaseWorkCode.NO_PART in err.getvalue() and "hint: " in err.getvalue()
