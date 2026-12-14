"""The archives of a deployment, from plain values: the same on a developer's machine and on a runner.

A csCMake build says its deployments (``cs_deployment``) in ``cs-deployments.json``, in its build folder (a
configuration's own with a single-config generator): for each, the configurations it is made in and its folder in each,
made by the install. Each of those the build has is archived, under one folder named as the archive: a zip on Windows,
else a tar.gz; the same bytes for the same files. Beside the archives, ``.csOrchestratorDeployment``: what the record
takes of them.
"""

import json
import os
import shutil
import sys
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePath
from typing import Any

from csorchestrator.ci.archive import file_sha256, write_archive
from csorchestrator.domain.configuration import Configuration, describe_configurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Deployment
from csorchestrator.domain.release import (
    ARCHIVE_SUFFIX,
    DEPLOYMENT_SUFFIX,
    DeploymentBuilt,
    deployment_data,
    deployment_stem,
)
from csorchestrator.domain.result import Result

DEPLOYMENTS_FILE = "cs-deployments.json"
ZIP_SUFFIX = ".zip"
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
"""The oldest a zip can say."""


class DeploymentCode(StrEnum):
    NOT_BUILT = "deployment.not-built"
    DATA = "deployment.data"
    UNKNOWN = "deployment.unknown"
    CONFIGURATION = "deployment.configuration"
    NOT_MADE = "deployment.not-made"
    WRITE = "deployment.write"


@dataclass(frozen=True, kw_only=True)
class DeploymentWork:
    """The archives of ``deployment`` in the release ``project`` ``version``, made by the build in ``build`` in some of
    its ``configurations``, in ``out`` (made again whole); ``part``: the variant in their names."""

    project: str
    version: str
    deployment: Deployment
    part: str
    configurations: tuple[Configuration, ...]
    build: PurePath
    out: PurePath


def _error(code: DeploymentCode, message: str, hint: str | None = None) -> Result[Any]:
    return Result.failure([Diagnostic.error(code, message, hint=hint)])


def make_deployment(work: DeploymentWork) -> Result[tuple[str, ...]]:
    folders = deployed_folders(Path(work.build), work.deployment, work.configurations)
    if folders.value is None:
        return Result.failure(folders.errors)
    out = Path(work.out)
    start = deployment_stem(work.deployment, work.project, work.version)
    zipped = sys.platform == "win32"
    built: list[DeploymentBuilt] = []
    said: list[str] = []
    try:
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        for configuration, folder in folders.value.items():
            stem = f"{start}-{configuration.name}-{work.part}"
            archive = out / (stem + (ZIP_SUFFIX if zipped else ARCHIVE_SUFFIX))
            if zipped:
                write_zip(folder, archive, stem)
            else:
                write_archive(folder, archive, stem)
            built.append(DeploymentBuilt(configuration, archive.name, file_sha256(archive)))
            said += [f"{archive.name}: {work.deployment.name} ({configuration.name})", f"sha256 {built[-1].sha256}"]
        data = json.dumps(deployment_data(work.deployment.name, built), indent=2) + "\n"
        (out / f"{start}-{work.part}{DEPLOYMENT_SUFFIX}").write_text(data, encoding="utf-8")
    except OSError as e:
        return _error(DeploymentCode.WRITE, f"cannot write the deployment {work.deployment.name} in {out}: {e}")
    return Result.success(tuple(said))


def deployed_folders(
    build: Path, deployment: Deployment, configurations: Sequence[Configuration]
) -> Result[Mapping[Configuration, Path]]:
    """The folder of ``deployment`` in each of ``configurations`` it is made in (at least one), each there."""
    name = deployment.name
    places = (build, *(build / c.name for c in configurations))
    files = [p / DEPLOYMENTS_FILE for p in places if (p / DEPLOYMENTS_FILE).is_file()]
    if not files:
        hint = "run its build first (csCMake 1.3.0 or newer)"
        return _error(DeploymentCode.NOT_BUILT, f"{deployment.repo}: no {DEPLOYMENTS_FILE} in {build}", hint)
    made_in: dict[str, Path] = {}  # by CMake's name of the configuration
    others: set[str] = set()
    found = False
    for file in files:
        try:
            for entry in json.loads(file.read_text(encoding="utf-8"))["deployments"]:
                if entry["name"] != name:
                    others.add(str(entry["name"]))
                    continue
                found = True
                made_in |= {str(c): Path(entry["folders"][c]) for c in entry["configs"]}
        except (OSError, ValueError, KeyError, TypeError) as e:
            return _error(DeploymentCode.DATA, f"{file}: not read ({type(e).__name__}: {e})")
    if not found:
        has = f"it has {', '.join(sorted(others))}" if others else "it has none"
        message = f"{deployment.repo} has no deployment {name!r} ({has})"
        return _error(DeploymentCode.UNKNOWN, message, f"its CMakeLists.txt: cs_deployment({name} TARGETS ...)")
    by_name = {c.lower(): folder for c, folder in made_in.items()}
    folders = {c: by_name[c.name.lower()] for c in configurations if c.name.lower() in by_name}
    if not folders:
        message = (
            f"the deployment {name} of {deployment.repo} is made in {', '.join(made_in)}, not in a configuration built"
            f" ({describe_configurations(configurations)})"
        )
        return _error(DeploymentCode.CONFIGURATION, message, "build one of them, or cs_deployment(... CONFIGS ...)")
    missing = [str(folder) for folder in folders.values() if not folder.is_dir()]
    if missing:
        message = f"the deployment {name} of {deployment.repo} is not made: no {', '.join(missing)}"
        return _error(DeploymentCode.NOT_MADE, message, "run its build's install: it makes the deployments")
    return Result.success(folders)


def deployments_made(folder: Path) -> list[tuple[str, str]]:
    """The deployments in csCMake's deploy folder of a variant, ``<folder>/<repository>/<name>-<Configuration>``:
    (repository, name), each once."""
    made = {(p.parent.name, p.name.rpartition("-")[0]) for p in folder.glob("*/*-*") if p.is_dir()}
    return sorted(made)


def write_zip(folder: Path, archive: Path, top: str) -> None:
    """``folder``'s files as a zip, under ``top/``, the same bytes for the same files: sorted, no times."""
    files = [Path(root) / name for root, _, names in os.walk(folder) for name in names]
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
        for path in sorted(files, key=lambda p: p.relative_to(folder).as_posix()):
            info = zipfile.ZipInfo(f"{top}/{path.relative_to(folder).as_posix()}", _ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            with path.open("rb") as content, zipped.open(info, "w", force_zip64=True) as target:
                shutil.copyfileobj(content, target)
