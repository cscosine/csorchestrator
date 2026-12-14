"""The local handler of a provider: a release made here by the S3c steps (a provider project), then read from its
folder by a consumer's provide step."""

import shutil
import tarfile
from pathlib import Path

import pytest

from csorchestrator.api.extension import BackendKind, make_backend
from csorchestrator.api.project import Project
from csorchestrator.ci.archive import inside
from csorchestrator.ci.provide_work import PROVIDED, ProvideCode
from csorchestrator.domain.cscmake_build import name_sources
from csorchestrator.domain.events import RunFinished, Status, StepFinished, StepOutput
from csorchestrator.domain.package import Package
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.provide_step import ProvideStep
from csorchestrator.domain.providing import ProviderRequest, ProvidingCode
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.system import SYSTEM_FILE
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.executor import Executor
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE
from tests.backends.test_local_release import RELEASE_ONLY, _installed, _repository, _write

LINUX = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
CLANG = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.CLANG, Generator.NINJA)
ARM = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.ARM64, Compiler.GCC, Generator.NINJA)


@pytest.fixture(scope="module")
def release(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The release libs 1.2.0 of LINUX: eigen3 (headers), fmt (debug, release), fmt-eigen (headers, on both)."""
    workspace = tmp_path_factory.mktemp("provider") / "ws"
    for folder in ("src/csCMake", "src/eigen3", "src/fmt", "src/fmt-eigen"):
        _repository(workspace / folder)
    _installed(workspace)
    _write(
        workspace / "install" / LINUX.name / "fmt-eigen/lib/cmake/fmt-eigen/fmt-eigenConfigVersion.cmake",
        'set(PACKAGE_VERSION "1.0.1")\n',
    )
    p = Project("libs", variants=(LINUX,), git="https://example.com/org", version="1.2.0")
    p.repo("csCMake", ref="v1.4.0")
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
    version: str = "1.2.0",
    folders: tuple[tuple[str, Path], ...] = (),
    host: str | None = None,
) -> ProvideStep:
    return ProvideStep(
        id="provide",
        scope=PerVariant(variant),
        requests=(ProviderRequest("libs", version, packages),),
        system="linux",
        host=host,
        folders=(*((("libs", folder),) if folder is not None else ()), *folders),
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
    assert sorted(p.name for p in libs.iterdir()) == [SYSTEM_FILE, "eigen3", "fmt", "fmt-eigen"]  # its dependencies too
    assert (libs / "fmt/lib/cmake/fmt/fmt-targets-debug.cmake").is_file() and (libs / "fmt" / PROVIDED).is_file()
    assert lines[0] == f"libs 1.2.0: {LINUX.name} (this variant), from the recipe"  # what, why, the trail
    assert lines[1] == f"  fmt-eigen 1.0.1 (release): libs/{LINUX.name}/fmt-eigen, unpacked"
    assert len(lines) == 4
    again = _outcome(workspace, _provide(release, "fmt-eigen"))[2]
    assert all(line.endswith("up to date") for line in again[1:])


def test_a_release_of_github_is_downloaded_once(release: Path, tmp_path: Path) -> None:
    """``file://`` in place of GitHub, the same addresses: what is needed only, then no network."""
    published = tmp_path / "me/libs/releases/download/v1.2.0"
    shutil.copytree(release, published)
    step = _provide(None, "fmt", host=(tmp_path / "me").as_uri())
    workspace = tmp_path / "consumer"
    status, codes, lines = _outcome(workspace, step)
    assert (status, codes) == (Status.SUCCESS, [])  # a published one: no warning
    downloads = workspace / "downloads/libs-1.2.0"
    (archive,) = published.glob("*-fmt-12*.tar.gz")
    assert sorted(p.name for p in downloads.iterdir()) == sorted(["libs-1.2.0.csOrchestratorManifest", archive.name])
    assert [line.split("/")[-1] for line in lines if line.startswith("downloading")] == [
        "libs-1.2.0.csOrchestratorManifest",
        archive.name,
    ]
    assert (workspace / "libs" / LINUX.name / "fmt" / PROVIDED).is_file()

    original = archive.read_bytes()
    shutil.rmtree(published)
    status, _, lines = _outcome(workspace, step)
    assert status is Status.SUCCESS and lines[-1].endswith("up to date") and len(lines) == 2
    (downloads / archive.name).write_bytes(b"cut")  # not the manifest's: asked again, then checked
    assert _outcome(workspace, step)[:2] == (Status.FAILED, [ProvideCode.DOWNLOAD])
    published.mkdir()
    archive.write_bytes(b"another file")
    assert _outcome(workspace, step)[:2] == (Status.FAILED, [ProvideCode.ARCHIVE])
    archive.write_bytes(original)
    assert _outcome(workspace, step)[0] is Status.SUCCESS


def test_a_release_of_this_machine_is_any_candidate_of_its_version(release: Path, tmp_path: Path) -> None:
    """A build makes the final version: the folder stands in for the candidate the recipe names."""
    for version, status in (("1.2.0-rc3", Status.SUCCESS), ("1.3.0-rc1", Status.FAILED)):
        assert _outcome(tmp_path / version, _provide(release, "fmt", version=version))[0] is status


def test_a_release_not_published_is_said(tmp_path: Path) -> None:
    step = _provide(None, "fmt", host=tmp_path.as_uri())
    assert _outcome(tmp_path / "consumer", step)[:2] == (Status.FAILED, [ProvideCode.DOWNLOAD])


def test_a_consumer_of_another_variant_takes_the_most_compatible(release: Path, tmp_path: Path) -> None:
    """A folder no provider reaches: a warning (a misspelt name)."""
    step = _provide(release, "fmt", variant=CLANG, folders=(("lisb", release),))
    status, codes, lines = _outcome(tmp_path / "consumer", step)
    assert status is Status.SUCCESS and codes == [
        ProvidingCode.PICKED,
        ProvideCode.LOCAL_RELEASE,
        ProvideCode.FOLDER_UNUSED,
    ]
    assert lines[0] == f"libs 1.2.0: {LINUX.name} (the most compatible: another compiler), from the recipe"
    assert (tmp_path / "consumer" / "libs" / CLANG.name / "fmt" / PROVIDED).is_file()


def test_every_problem_at_once_each_naming_its_package(release: Path, tmp_path: Path) -> None:
    """Nothing unpacked when one is wrong."""
    copy = tmp_path / "release"
    copy.mkdir()
    for file in release.iterdir():
        (copy / file.name).write_bytes(file.read_bytes())
    eigen = next(copy.glob("*eigen3*.tar.gz"))
    eigen.write_bytes(eigen.read_bytes() + b"changed")
    step = _provide(copy, "nothere", "fmt", "eigen3")
    status, codes, _ = _outcome(tmp_path / "consumer", step)
    assert status is Status.FAILED
    assert codes == [ProvidingCode.PACKAGE_UNKNOWN, ProvideCode.ARCHIVE]
    assert not (tmp_path / "consumer" / "libs").exists()


@pytest.mark.parametrize(
    ("step", "code"),
    [
        (lambda release: _provide(None, "fmt"), ProvideCode.NO_SOURCE),
        (lambda release: _provide(release, "fmt", version="9.9.9"), ProvideCode.MANIFEST),  # no such manifest
        (lambda release: _provide(release, "fmt", variant=ARM), ProvidingCode.VARIANT_MISSING),  # none fits
    ],
)
def test_a_release_that_cannot_be_read(release: Path, tmp_path: Path, step: object, code: str) -> None:
    status, codes, _ = _outcome(tmp_path / "consumer", step(release))  # type: ignore[operator]
    assert (status, codes) == (Status.FAILED, [code])


def _member(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, link
    return info


def test_an_archive_member_outside_its_folder_is_refused() -> None:
    assert inside(_member("lib/libfmt.a"))
    assert inside(_member("lib/libfmt.so", tarfile.SYMTYPE, "libfmt.so.12"))
    assert inside(_member("lib/a/b", tarfile.SYMTYPE, "../c"))
    assert not inside(_member("/etc/passwd"))
    assert not inside(_member("../outside"))
    assert not inside(_member("lib/x", tarfile.SYMTYPE, "../../outside"))
    assert not inside(_member("lib/x", tarfile.SYMTYPE, "/etc/passwd"))
    assert not inside(_member("dev", tarfile.CHRTYPE))
