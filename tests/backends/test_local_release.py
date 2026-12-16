"""The local handlers of a variant's part of a release: its packages and its record, made of install folders written
here (no build) and of git repositories made here."""

import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

from csorchestrator.api.extension import BackendKind, make_backend
from csorchestrator.api.project import Project, ProjectTag
from csorchestrator.ci.archive import file_sha256, write_archive
from csorchestrator.ci.release_work import ReleaseWorkCode, installed_configurations, package_version
from csorchestrator.domain.cscmake_build import name_sources
from csorchestrator.domain.events import RunFinished, Status, StepFinished
from csorchestrator.domain.package import Package
from csorchestrator.domain.plan import SkipReason, make_plan
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.profile import Profile, Selection, StepTarget, TagTarget
from csorchestrator.domain.release import ReleaseCode, Where, manifest_from_data, record_from_data
from csorchestrator.domain.scope import Variant
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.executor import Executor
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE

LINUX = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
RELEASE_ONLY = Profile(name="release", selections=(Selection(target=TagTarget(ProjectTag.RELEASE)),))


CLANG = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.CLANG, Generator.NINJA)


def _project(*, fmt_version: str | None = None, variants: tuple[Variant, ...] = (LINUX,)) -> Project:
    p = Project("libs", variants=variants, git="https://github.com/org", version="1.2.0")
    p.repo("csCMake", ref="v1.4.0")
    p.repo("eigen3", ref="v5").build(cscmake.CsCMake(RELEASE)).publish(Package.HEADERS)
    p.repo("fmt", ref="v12").build(cscmake.CsCMake(DEBUG, RELEASE)).publish(version=fmt_version)
    return p


def _git(folder: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    done = subprocess.run(["git", *who, *args], cwd=folder, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _repository(folder: Path) -> str:
    """A repository with one commit: its commit."""
    folder.mkdir(parents=True)
    (folder / "README").write_text(folder.name)
    _git(folder, "init", "-q")
    _git(folder, "add", "-A")
    _git(folder, "commit", "-q", "-m", "first")
    return _git(folder, "rev-parse", "HEAD")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _installed(workspace: Path, *, fmt_configurations: tuple[str, ...] = ("debug", "release")) -> None:
    install = workspace / "install" / LINUX.name
    _write(install / "eigen3/share/eigen3/cmake/Eigen3ConfigVersion.cmake", 'set(PACKAGE_VERSION "5.0.1")\n')
    _write(install / "eigen3/share/eigen3/cmake/Eigen3Targets.cmake", "# interface\n")
    _write(install / "eigen3/include/eigen3/Eigen/Core", "// core\n")
    cmake = install / "fmt/lib/cmake/fmt"
    _write(cmake / "fmt-config-version.cmake", '# set(PACKAGE_VERSION "0")\nset(PACKAGE_VERSION "12.1.0")\n')
    for configuration in fmt_configurations:
        _write(cmake / f"fmt-targets-{configuration}.cmake", "# targets\n")
    _write(install / "fmt/lib/libfmt.a", "lib")


def _run(workspace: Path, project: Project, off: tuple[Variant, ...] = ()) -> list[object]:
    backend = make_backend(BackendKind.LOCAL, ()).value
    assert backend is not None
    plan = make_plan(name_sources(project.steps(), "libs"), RELEASE_ONLY, off=dict.fromkeys(off, SkipReason.NOT_HERE))
    assert plan.value is not None, plan.errors
    bus = EventBus()
    events: list[object] = []
    bus.subscribe(events.append)
    Executor(plan=plan.value, backend=backend, bus=bus, workspace=workspace).run()
    return events


def _status(events: list[object]) -> tuple[Status, list[str]]:
    finished = events[-1]
    assert isinstance(finished, RunFinished)
    return finished.status, [d.code for e in events if isinstance(e, StepFinished) for d in e.diagnostics]


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    for folder in ("src/csCMake", "src/eigen3", "src/fmt"):
        _repository(workspace / folder)
    _installed(workspace)
    return workspace


def test_a_release_of_the_variants_built_here(tmp_path: Path) -> None:
    """The other variant not built here: a partial release, a warning; the folder holds what a GitHub release's
    assets would."""
    workspace = _workspace(tmp_path)
    assert _status(_run(workspace, _project(variants=(LINUX, CLANG)), off=(CLANG,))) == (
        Status.SUCCESS,
        [ReleaseCode.VARIANT_MISSING],
    )
    folder = workspace / "release" / "libs-1.2.0"
    manifest = manifest_from_data(json.loads((folder / "libs-1.2.0.csOrchestratorManifest").read_text())).value
    assert manifest is not None and manifest.missing == (CLANG.name,) and list(manifest.variants) == [LINUX.name]
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        [
            "libs-1.2.0.csOrchestratorManifest",
            "libs-1.2.0-eigen3-5.0.1-linux.tar.gz",
            f"libs-1.2.0-fmt-12.1.0-{LINUX.name}.tar.gz",
        ]
    )
    (folder / "stale.tar.gz").write_text("from an earlier release")
    _run(workspace, _project(variants=(LINUX, CLANG)), off=(CLANG,))
    assert not (folder / "stale.tar.gz").exists()  # made again whole


def test_a_release_with_no_part_built(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    profile = Profile(name="release", selections=(Selection(target=StepTarget("release")),))
    backend = make_backend(BackendKind.LOCAL, ()).value
    plan = make_plan(name_sources(_project().steps(), "libs"), profile).value
    assert backend is not None and plan is not None
    bus = EventBus()
    events: list[object] = []
    bus.subscribe(events.append)
    Executor(plan=plan, backend=backend, bus=bus, workspace=workspace).run()
    assert _status(events) == (Status.FAILED, [ReleaseWorkCode.NO_PART])


def test_the_packages_and_the_record_of_a_variant(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    commits = {
        "csCMake": _repository(workspace / "src" / "csCMake"),
        "eigen3": _repository(workspace / "src/eigen3"),
        "fmt": _repository(workspace / "src/fmt"),
    }
    (workspace / "src/fmt/new.cpp").write_text("// not committed\n")
    _git(workspace / "src/fmt", "remote", "add", "origin", "git@github.com:org/fmt.git")
    _installed(workspace)
    events = _run(workspace, _project())
    assert _status(events) == (Status.SUCCESS, [])
    assert any("built with local changes: fmt (new.cpp)" in str(e) for e in events)

    folder = workspace / "release" / LINUX.name
    record = record_from_data(
        json.loads((folder / f"libs-1.2.0-{LINUX.name}.csOrchestratorManifestPart").read_text())
    ).value
    assert record is not None
    assert (record.project, record.version, record.variant) == ("libs", "1.2.0", LINUX.name)
    assert (record.built.where, record.built.cscmake) == (Where.LOCAL, "v1.4.0")
    assert {n: (s.ref, s.commit, s.changes) for n, s in record.sources.items()} == {
        "csCMake": ("v1.4.0", commits["csCMake"], False),
        "eigen3": ("v5", commits["eigen3"], False),
        "fmt": ("v12", commits["fmt"], True),
    }
    assert {n: s.url for n, s in record.sources.items() if s.url} == {"fmt": "https://github.com/org/fmt"}
    fmt, eigen = record.packages["fmt"], record.packages["eigen3"]
    assert (fmt.version, fmt.configurations) == ("12.1.0", (DEBUG, RELEASE))
    assert fmt.archive == f"libs-1.2.0-fmt-12.1.0-{LINUX.name}.tar.gz"
    assert (eigen.version, eigen.configurations, eigen.archive) == (
        "5.0.1",
        (RELEASE,),
        "libs-1.2.0-eigen3-5.0.1-linux.tar.gz",
    )
    assert file_sha256(folder / "fmt" / fmt.archive) == fmt.sha256
    with tarfile.open(folder / "fmt" / fmt.archive) as archive:
        assert "lib/cmake/fmt/fmt-targets-debug.cmake" in archive.getnames()


def test_a_version_given_by_the_recipe_is_the_packages(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    for folder in ("src/csCMake", "src/eigen3", "src/fmt"):
        _repository(workspace / folder)
    _installed(workspace)
    assert _status(_run(workspace, _project(fmt_version="12.2.0"))) == (Status.SUCCESS, [])
    stem = f"libs-1.2.0-fmt-12.2.0-{LINUX.name}"
    data = json.loads((workspace / "release" / LINUX.name / "fmt" / f"{stem}.csOrchestratorPackage").read_text())
    assert (data["schema"], data["version"], data["archive"]) == (
        "csorchestrator-package/1",
        "12.2.0",
        f"{stem}.tar.gz",
    )


def test_a_package_holds_every_configuration_its_build_declares(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    for folder in ("src/csCMake", "src/eigen3", "src/fmt"):
        _repository(workspace / folder)
    _installed(workspace, fmt_configurations=("release",))
    status, codes = _status(_run(workspace, _project()))
    assert status is Status.FAILED and ReleaseWorkCode.CONFIGURATION in codes


def test_an_archive_is_the_same_bytes_for_the_same_files(tmp_path: Path) -> None:
    folder = tmp_path / "install"
    _write(folder / "include/a.h", "a")
    _write(folder / "bin/tool", "#!/bin/sh\n")
    (folder / "bin/tool").chmod(0o775)
    write_archive(folder, tmp_path / "first.tar.gz")
    os.utime(folder / "include/a.h", (1, 1))
    (folder / "bin/tool").chmod(0o700)
    write_archive(folder, tmp_path / "second.tar.gz")
    assert file_sha256(tmp_path / "first.tar.gz") == file_sha256(tmp_path / "second.tar.gz")
    with tarfile.open(tmp_path / "first.tar.gz") as archive:
        members = {m.name: m for m in archive.getmembers()}
    assert list(members) == ["bin", "bin/tool", "include", "include/a.h"]
    executable = 0o644 if sys.platform == "win32" else 0o755  # no executable bit on Windows
    assert (members["bin/tool"].mode, members["include/a.h"].mode, members["bin/tool"].mtime) == (executable, 0o644, 0)


def test_a_packages_version_is_the_one_named_as_its_repository(tmp_path: Path) -> None:
    _write(tmp_path / "lib/cmake/zstd/zstdConfigVersion.cmake", 'set(PACKAGE_VERSION "1.5.7")')
    _write(tmp_path / "lib/cmake/extra/extraConfigVersion.cmake", 'set(PACKAGE_VERSION "0.1")')
    assert package_version(tmp_path, "ZSTD").value == "1.5.7"
    assert package_version(tmp_path, "other").errors[0].code == ReleaseWorkCode.VERSION
    assert package_version(tmp_path / "lib/cmake/extra", "other").value == "0.1"  # the only one
    assert "no CMake version file" in package_version(tmp_path / "include", "x").errors[0].message


def test_a_package_without_targets_of_a_configuration_is_headers_only(tmp_path: Path) -> None:
    _write(tmp_path / "share/x/xTargets.cmake", "")
    assert installed_configurations(tmp_path, (RELEASE,)).value == (RELEASE,)
