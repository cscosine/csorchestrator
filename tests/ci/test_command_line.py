"""The command of a piece of work and back: the same work; a problem said, the exit code."""

import io
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from csorchestrator.ci.command_line import PROGRAM, Work, main, words, work_of
from csorchestrator.ci.release_work import PackageWork, RecordWork, ReleaseWork, ReleaseWorkCode, SourceFolder
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.package import Package, Published
from csorchestrator.domain.release import Where, expected_release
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
EVERY_ONE_THERE = replace(RECORD, packages=None)
RELEASE = ReleaseWork(
    expected=EXPECTED, parts=PurePosixPath("_csw/release"), out=PurePosixPath("_csw/release/l"), where=Where.GITHUB
)


@pytest.mark.parametrize("work", [PACKAGE, RECORD, NOTHING, EVERY_ONE_THERE, RELEASE], ids=range(5))
def test_a_command_is_its_work(work: Work) -> None:
    program, *argv = words(work)
    assert program == PROGRAM and work_of(argv).value == work


def test_a_problem_is_said(tmp_path: Path) -> None:
    err = io.StringIO()
    argv = ["release", "--where", "github", "--parts", str(tmp_path), "--out", str(tmp_path / "o"), "--expected"]
    assert main([*argv, "{}"], out=io.StringIO(), err=err) == 1 and "packages is not" in err.getvalue()
    assert main([*argv, words(RELEASE)[-1]], out=io.StringIO(), err=err) == 1
    assert ReleaseWorkCode.NO_PART in err.getvalue() and "hint: " in err.getvalue()
