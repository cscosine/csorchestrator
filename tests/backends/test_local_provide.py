"""The local handler of a provider: a release made here by the S3c steps (a provider project), then read from its
folder by a consumer's provide step."""

import tarfile
from pathlib import Path

import pytest

from csorchestrator.api.extension import BackendKind, make_backend
from csorchestrator.api.project import Project
from csorchestrator.backends.local_provide import PROVIDED, ProvideCode, _inside
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.cscmake_build import name_sources
from csorchestrator.domain.events import RunFinished, Status, StepFinished, StepOutput
from csorchestrator.domain.package import Package
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.providing import ProvideStep
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.executor import Executor
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE
from tests.backends.test_local_release import RELEASE_ONLY, _installed, _repository, _write

LINUX = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
ORIN = cscmake.variant(
    Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.ARM64, Compiler.GCC, Generator.NINJA
)  # only its name is used: a consumer variant with LINUX as its "twin"


@pytest.fixture(scope="module")
def release(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The release libs 1.2.0 of LINUX: eigen3 (headers), fmt (debug, release), fmt-eigen (headers, on both)."""
    workspace = tmp_path_factory.mktemp("provider") / "ws"
    for folder in ("csCMake", "src/eigen3", "src/fmt", "src/fmt-eigen"):
        _repository(workspace / folder)
    _installed(workspace)
    _write(
        workspace / "install" / LINUX.name / "fmt-eigen/lib/cmake/fmt-eigen/fmt-eigenConfigVersion.cmake",
        'set(PACKAGE_VERSION "1.0.1")\n',
    )
    p = Project("libs", variants=(LINUX,), git="https://example.com/org", version="1.2.0")
    p.repo("csCMake", ref="v1.4.0", folder=cscmake.FOLDER)
    eigen = p.repo("eigen3", ref="v5").build(cscmake.CsCMake(RELEASE)).publish(Package.HEADERS)
    fmt = p.repo("fmt", ref="v12").build(cscmake.CsCMake(DEBUG, RELEASE)).publish()
    p.repo("fmt-eigen", ref="v1").build(cscmake.CsCMake(RELEASE)).depends_on(eigen, fmt).publish(Package.HEADERS)
    events = _execute(workspace, p.steps(), RELEASE_ONLY)
    assert isinstance(events[-1], RunFinished) and events[-1].status is Status.SUCCESS, events[-1]
    return workspace / "release" / "libs-1.2.0"


def _execute(workspace: Path, steps: object, profile: object) -> list[object]:
    backend = make_backend(BackendKind.LOCAL, ()).value
    plan = make_plan(name_sources(steps, "x"), profile)  # type: ignore[arg-type]
    assert backend is not None and plan.value is not None, plan.errors
    bus = EventBus()
    events: list[object] = []
    bus.subscribe(events.append)
    workspace.mkdir(parents=True, exist_ok=True)
    Executor(plan=plan.value, backend=backend, bus=bus, workspace=workspace).run()
    return events


def _provide(
    folder: Path | None,
    *packages: str,
    variant: Variant = LINUX,
    candidates: tuple[str, ...] | None = None,
    configurations: tuple[Configuration, ...] = (),
    version: str = "1.2.0",
) -> ProvideStep:
    return ProvideStep(
        id="provide/libs",
        scope=PerVariant(variant),
        provider="libs",
        version=version,
        packages=packages,
        candidates=candidates or (variant.name,),
        system="linux",
        configurations_needed=configurations,
        folder=folder,
    )


def _outcome(workspace: Path, step: ProvideStep) -> tuple[Status, list[str], list[str]]:
    """The status, the codes of the step's diagnostics, its output lines."""
    events = _execute(workspace, (step,), ALL)
    finished = events[-1]
    assert isinstance(finished, RunFinished)
    codes = [str(d.code) for e in events if isinstance(e, StepFinished) for d in e.diagnostics]
    lines = [e.line for e in events if isinstance(e, StepOutput)]
    return finished.status, codes, lines


def test_the_packages_named_and_theirs_unpacked_into_libs(release: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "consumer"
    status, codes, lines = _outcome(workspace, _provide(release, "fmt-eigen"))
    assert (status, codes) == (Status.SUCCESS, [ProvideCode.LOCAL_RELEASE])  # every run says it is a local release
    libs = workspace / "libs" / LINUX.name
    assert sorted(p.name for p in libs.iterdir()) == ["eigen3", "fmt", "fmt-eigen"]  # its dependencies too
    assert (libs / "fmt/lib/cmake/fmt/fmt-targets-debug.cmake").is_file() and (libs / "fmt" / PROVIDED).is_file()
    assert lines[0] == f"fmt-eigen 1.0.1 (release): libs/{LINUX.name}/fmt-eigen, unpacked"
    assert len(lines) == 3
    again = _outcome(workspace, _provide(release, "fmt-eigen"))[2]
    assert all(line.endswith("up to date") for line in again)


def test_an_orin_consumer_takes_the_generic_twin(release: Path, tmp_path: Path) -> None:
    step = _provide(release, "fmt", variant=ORIN, candidates=("csv1-linux-orin-made-up", LINUX.name))
    status, _, lines = _outcome(tmp_path / "consumer", step)
    assert status is Status.SUCCESS and lines[0].endswith(f"(from {LINUX.name}, the generic twin)")


def test_every_problem_at_once_each_naming_its_package(release: Path, tmp_path: Path) -> None:
    """Nothing unpacked when one is wrong."""
    copy = tmp_path / "release"
    copy.mkdir()
    for file in release.iterdir():
        (copy / file.name).write_bytes(file.read_bytes())
    eigen = next(copy.glob("*eigen3*.tar.gz"))
    eigen.write_bytes(eigen.read_bytes() + b"changed")
    paranoid = Configuration("paranoid")
    step = _provide(copy, "nothere", "fmt", "eigen3", configurations=(DEBUG, RELEASE, paranoid))
    status, codes, _ = _outcome(tmp_path / "consumer", step)
    assert status is Status.FAILED
    assert codes == [ProvideCode.PACKAGE_UNKNOWN, ProvideCode.CONFIGURATION, ProvideCode.ARCHIVE]
    assert not (tmp_path / "consumer" / "libs").exists()


@pytest.mark.parametrize(
    ("step", "code"),
    [
        (lambda release: _provide(None, "fmt"), ProvideCode.NO_SOURCE),
        (lambda release: _provide(release, "fmt", version="9.9.9"), ProvideCode.MANIFEST),  # no such manifest
        (lambda release: _provide(release, "fmt", variant=ORIN), ProvideCode.VARIANT_MISSING),
    ],
)
def test_a_release_that_cannot_be_read(release: Path, tmp_path: Path, step: object, code: ProvideCode) -> None:
    status, codes, _ = _outcome(tmp_path / "consumer", step(release))  # type: ignore[operator]
    assert (status, codes) == (Status.FAILED, [code])


def _member(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, link
    return info


def test_an_archive_member_outside_its_folder_is_refused() -> None:
    assert _inside(_member("lib/libfmt.a"))
    assert _inside(_member("lib/libfmt.so", tarfile.SYMTYPE, "libfmt.so.12"))
    assert _inside(_member("lib/a/b", tarfile.SYMTYPE, "../c"))
    assert not _inside(_member("/etc/passwd"))
    assert not _inside(_member("../outside"))
    assert not _inside(_member("lib/x", tarfile.SYMTYPE, "../../outside"))
    assert not _inside(_member("lib/x", tarfile.SYMTYPE, "/etc/passwd"))
    assert not _inside(_member("dev", tarfile.CHRTYPE))
