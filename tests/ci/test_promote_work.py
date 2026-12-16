"""A release as a candidate, and the final made of a candidate: repositories made here, their releases' files in the
folders a ``file://`` address finds them at, as on GitHub."""

import json
import shutil
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from csorchestrator.ci.archive import file_sha256
from csorchestrator.ci.promote_work import PromoteCode, PromoteWork, StampWork, make_promote, make_stamp
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.package import Package
from csorchestrator.domain.release import (
    Built,
    DeploymentBuilt,
    Expected,
    Manifest,
    PackageBuilt,
    PackageSpec,
    Record,
    Source,
    Where,
    manifest_data,
    manifest_from_data,
)
from csorchestrator.foundation.cancel import CancellationToken
from tests.backends.test_local_release import _git, _repository

DEBUG = Configuration("debug")


def _release(folder: Path, project: str, version: str, providers: Mapping[str, str], origin: str | None = None) -> None:
    """A release's files: a package and a deployment, of one variant."""
    folder.mkdir(parents=True)
    names = [f"{project}-{version}-fmt-12.1.0-linux.tar.gz", f"{project}-{version}-app-debug-linux.tar.gz"]
    for name, text in zip(names, ("fmt", "app"), strict=True):
        (folder / name).write_text(text)
    fmt, app = ((name, file_sha256(folder / name)) for name in names)
    record = Record(
        project,
        version,
        "linux",
        Built(Where.GITHUB, "2026-12-14T10:00:00+00:00", "1.0.0"),
        {"fmt": Source("v12", "4b1e9c7")},
        {"fmt": PackageBuilt("12.1.0", (DEBUG,), *fmt)},
        {"app": (DeploymentBuilt(DEBUG, *app),)},
    )
    packages = {"fmt": PackageSpec(Package.BINARIES)}
    expected = Expected(project, version, packages, ("linux",), {}, {}, providers, {"app": "fmt"})
    manifest = Manifest(Where.GITHUB, expected, {"linux": record}, origin)
    (folder / manifest.file_name).write_text(json.dumps(manifest_data(manifest)))


class _GitHub:
    """The repositories of an organisation, and their releases."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.commit = _repository(folder / "libs")

    def tag(self, *tags: str) -> None:
        for tag in tags:
            _git(self.folder / "libs", "tag", tag)

    def commit_more(self) -> None:
        _git(self.folder / "libs", "commit", "-q", "--allow-empty", "-m", "more")

    def publish(
        self, version: str, project: str = "libs", origin: str | None = None, providers: Mapping[str, str] | None = None
    ) -> Path:
        folder = self.folder / project / "releases/download" / f"v{version}"
        _release(folder, project, version, providers or {}, origin)
        return folder


@pytest.fixture
def github(tmp_path: Path) -> _GitHub:
    return _GitHub(tmp_path / "org")


def _promote(github: _GitHub, out: Path) -> tuple[Manifest | None, list[tuple[str, str, str | None]]]:
    """The final 1.2.0 of ``libs``: its manifest, or the problems (code, message, hint)."""
    work = PromoteWork(project="libs", version="1.2.0", repository=(github.folder / "libs").as_uri(), out=out)
    done = make_promote(work, CancellationToken(), lambda _: None, out.with_name("summary.md"))
    if done.value is None:
        return None, [(d.code, d.message, d.hint) for d in done.errors]
    return manifest_from_data(json.loads((out / "libs-1.2.0.csOrchestratorManifest").read_text())).value, []


def test_the_last_candidate_published_on_the_commit(github: _GitHub, tmp_path: Path) -> None:
    """By number, not by text; one not published, or on another commit, is not it."""
    github.tag("v1.2.0-rc1")
    github.commit_more()
    github.tag("v1.2.0-rc9", "v1.2.0-rc10", "v1.2.0-rc11", "v1.2.0")
    for version in ("1.2.0-rc1", "1.2.0-rc9", "1.2.0-rc10"):
        github.publish(version)
    out = tmp_path / "out"
    manifest, _ = _promote(github, out)
    assert manifest is not None and manifest.promoted_from == "1.2.0-rc10" and manifest.version == "1.2.0"
    names = ["libs-1.2.0-app-debug-linux.tar.gz", "libs-1.2.0-fmt-12.1.0-linux.tar.gz"]
    assert sorted(p.name for p in out.iterdir()) == [*names, "libs-1.2.0.csOrchestratorManifest"]
    assert dict(manifest.variants["linux"].archives) == {name: file_sha256(out / name) for name in names}
    assert "Promoted from 1.2.0-rc10." in (tmp_path / "summary.md").read_text()


def test_no_candidate_to_promote(github: _GitHub, tmp_path: Path) -> None:
    """What to do: the next one on this commit, or wait for the one there."""
    _, ((code, message, _),) = _promote(github, tmp_path / "out")
    assert code == PromoteCode.TAGS and message.endswith("has no tag v1.2.0")
    github.tag("v1.2.0-rc3")
    github.publish("1.2.0-rc3")
    github.commit_more()
    github.tag("v1.2.0")
    _, ((code, message, hint),) = _promote(github, tmp_path / "out")
    assert code == PromoteCode.NO_CANDIDATE and hint is not None and hint.startswith("tag v1.2.0-rc4 on this commit")
    github.tag("v1.2.0-rc4")
    _, ((code, _, hint),) = _promote(github, tmp_path / "out")
    assert code == PromoteCode.NO_CANDIDATE and hint is not None and hint.startswith("let the run of v1.2.0-rc4")


def test_the_providers_as_they_were_promoted(github: _GitHub, tmp_path: Path) -> None:
    github.tag("v1.2.0-rc1", "v1.2.0")
    github.publish("1.2.0-rc1", providers={"base": "0.2.0-rc2", "qt": "6.12.0-cs.1", "old": "1.0.0-test"})
    _, problems = _promote(github, tmp_path / "out")
    assert [code for code, _, _ in problems] == [PromoteCode.PROVIDER] * 2
    assert problems[0][1].endswith("built against base 0.2.0-rc2, and 0.2.0 is not released")
    assert problems[0][2] == "release base 0.2.0 first (v0.2.0 where v0.2.0-rc2 is), then run this job again"
    assert "old 1.0.0-test" in problems[1][1]

    shutil.rmtree(github.folder / "libs/releases")
    github.publish("1.2.0-rc1", providers={"base": "0.2.0-rc2", "qt": "6.12.0-cs.1"})
    base = github.publish("0.2.0", "base", origin="0.2.0-rc3")  # another candidate: not what it was built against
    _, ((code, message, _),) = _promote(github, tmp_path / "out")
    assert code == PromoteCode.PROVIDER and message.endswith("and base 0.2.0 was promoted from 0.2.0-rc3")
    shutil.rmtree(base)
    github.publish("0.2.0", "base", origin="0.2.0-rc2")
    manifest, _ = _promote(github, tmp_path / "out")
    assert manifest is not None and manifest.expected.providers == {"base": "0.2.0", "qt": "6.12.0-cs.1"}
    assert not list((tmp_path / "out").glob("base*"))  # read only


def test_an_archive_not_the_manifests(github: _GitHub, tmp_path: Path) -> None:
    github.tag("v1.2.0-rc1", "v1.2.0")
    (archive,) = github.publish("1.2.0-rc1").glob("*fmt*")
    archive.write_text("another")
    assert _promote(github, tmp_path / "out")[1][0][0] == PromoteCode.ARCHIVE
    archive.unlink()
    assert _promote(github, tmp_path / "out")[1][0][0] == PromoteCode.DOWNLOAD


def test_a_release_as_its_candidate(tmp_path: Path) -> None:
    _release(tmp_path / "made", "libs", "1.2.0", {})
    work = StampWork(release=tmp_path / "made", version="1.2.0-rc2", out=tmp_path / "out")
    assert make_stamp(work).ok and not (tmp_path / "notes.md").exists()
    assert make_stamp(replace(work, notes=tmp_path / "notes.md", repository="https://github.com/org/libs")).ok
    assert (tmp_path / "notes.md").read_text(encoding="utf-8").startswith("## Download\n")
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == [
        "libs-1.2.0-rc2-app-debug-linux.tar.gz",
        "libs-1.2.0-rc2-fmt-12.1.0-linux.tar.gz",
        "libs-1.2.0-rc2.csOrchestratorManifest",
    ]
    for wrong in ("1.3.0-rc1", "1.2.0"):
        assert [d.code for d in make_stamp(replace(work, version=wrong)).errors] == [PromoteCode.NOT_A_CANDIDATE]
    made = tmp_path / "made/libs-1.2.0.csOrchestratorManifest"
    data = json.loads(made.read_text())
    data["platforms"] = {"linux": {"os_version": "ubuntu28.04"}}  # of a newer one: written again, it would be lost
    made.write_text(json.dumps(data))
    assert [d.code for d in make_stamp(work).errors] == [PromoteCode.NEWER]
    nothing = make_stamp(replace(work, release=tmp_path))
    assert [d.code for d in nothing.errors] == [PromoteCode.NO_RELEASE]
