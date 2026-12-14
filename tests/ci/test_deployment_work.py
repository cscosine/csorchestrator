"""The archives of a deployment, from what a csCMake build writes (``cs-deployments.json``, the deployed folders)."""

import json
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from csorchestrator.ci.archive import file_sha256
from csorchestrator.ci.deployment_work import (
    DEPLOYMENTS_FILE,
    DeploymentCode,
    DeploymentWork,
    deployments_made,
    make_deployment,
    write_zip,
)
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.package import Deployment
from csorchestrator.domain.release import deployment_from_data
from csorchestrator.domain.result import Result

DEBUG, RELEASE, MAPPED = Configuration("debug"), Configuration("release"), Configuration("relWithDebInfo")
SUFFIX = ".zip" if sys.platform == "win32" else ".tar.gz"


def says(build: Path, deploy: Path, configs: tuple[str, ...], name: str = "app") -> None:
    """What csCMake writes in a build folder."""
    folders = {c: (deploy / f"{name}-{c}").as_posix() for c in configs}
    entry = {"name": name, "project": "viewer", "configs": list(configs), "folders": folders}
    build.mkdir(parents=True, exist_ok=True)
    (build / DEPLOYMENTS_FILE).write_text(json.dumps({"version": 1, "deployments": [entry]}))


def made(deploy: Path, config: str, name: str = "app") -> None:
    program = deploy / f"{name}-{config}" / "bin" / "viewer"
    program.parent.mkdir(parents=True)
    program.write_text(config)
    program.chmod(0o755)


def _work(tmp_path: Path, *configurations: Configuration, repo: str = "viewer") -> DeploymentWork:
    return DeploymentWork(
        project="libs",
        version="1.2.0",
        deployment=Deployment("app", repo),
        part="linux-gcc",
        configurations=configurations,
        build=tmp_path / "build",
        out=tmp_path / "out",
    )


def _code(result: Result[tuple[str, ...]]) -> list[str]:
    return [d.code for d in result.diagnostics]


def _names(archive: Path) -> set[str]:
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as zipped:
            return set(zipped.namelist())
    with tarfile.open(archive) as tar:
        return {m.name for m in tar.getmembers() if m.isfile()}


@pytest.mark.parametrize("single", [False, True], ids=["multi-config", "single-config"])
def test_an_archive_per_configuration_it_is_made_in(tmp_path: Path, single: bool) -> None:
    """Of the configurations built, those the deployment lists; a single-config build says it in each folder."""
    deploy = tmp_path / "deploy"
    for folder in ("debug", "release", "relWithDebInfo") if single else ("",):
        says(tmp_path / "build" / folder, deploy, ("Release", "RelWithDebInfo", "Paranoid"))
    made(deploy, "Release")
    made(deploy, "RelWithDebInfo")
    done = make_deployment(_work(tmp_path, DEBUG, RELEASE, MAPPED))
    assert done.ok, done.diagnostics
    out = tmp_path / "out"
    (file,) = out.glob("*.csOrchestratorDeployment")
    assert file.name == "libs-1.2.0-viewer-app-linux-gcc.csOrchestratorDeployment"
    read = deployment_from_data(json.loads(file.read_text())).value
    assert read is not None
    name, built = read
    assert name == "app" and [d.configuration for d in built] == [RELEASE, MAPPED]
    assert built[0].archive == f"libs-1.2.0-viewer-app-release-linux-gcc{SUFFIX}"
    assert all(file_sha256(out / d.archive) == d.sha256 for d in built)
    assert _names(out / built[0].archive) == {"libs-1.2.0-viewer-app-release-linux-gcc/bin/viewer"}


def test_the_project_itself_is_not_named_twice(tmp_path: Path) -> None:
    says(tmp_path / "build", tmp_path / "deploy", ("Release",))
    made(tmp_path / "deploy", "Release")
    assert make_deployment(_work(tmp_path, RELEASE, repo="libs")).ok
    assert (tmp_path / "out" / f"libs-1.2.0-app-release-linux-gcc{SUFFIX}").is_file()


def test_what_is_wrong_with_a_deployment(tmp_path: Path) -> None:
    work = _work(tmp_path, RELEASE)
    assert _code(make_deployment(work)) == [DeploymentCode.NOT_BUILT]
    says(tmp_path / "build", tmp_path / "deploy", ("Release",), name="sample")
    unknown = make_deployment(work)
    assert _code(unknown) == [DeploymentCode.UNKNOWN] and "it has sample" in unknown.errors[0].message
    says(tmp_path / "build", tmp_path / "deploy", ("Debug",))
    assert _code(make_deployment(work)) == [DeploymentCode.CONFIGURATION]
    says(tmp_path / "build", tmp_path / "deploy", ("Release",))
    assert _code(make_deployment(work)) == [DeploymentCode.NOT_MADE]
    (tmp_path / "build" / DEPLOYMENTS_FILE).write_text("{}")
    assert _code(make_deployment(work)) == [DeploymentCode.DATA]
    assert not (tmp_path / "out").exists()


def test_the_deployments_made_in_a_variant(tmp_path: Path) -> None:
    for config in ("Debug", "Release"):
        made(tmp_path / "viewer", config)
    made(tmp_path / "other", "Release", name="sample")
    assert deployments_made(tmp_path) == [("other", "sample"), ("viewer", "app")]
    assert deployments_made(tmp_path / "none") == []


def test_a_zip_is_the_same_bytes_for_the_same_files(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / name / "bin").mkdir(parents=True)
        (tmp_path / name / "bin" / "tool.exe").write_text("tool")
        write_zip(tmp_path / name, tmp_path / f"{name}.zip", "app")
    assert (tmp_path / "a.zip").read_bytes() == (tmp_path / "b.zip").read_bytes()
    assert _names(tmp_path / "a.zip") == {"app/bin/tool.exe"}
