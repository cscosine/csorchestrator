from dataclasses import dataclass
from pathlib import Path
from typing import Any

from csorchestrator.frontend.github_workflow_translation.github_step_interface import GithubStepInterface
from csorchestrator.frontend.github_workflow_translation.yaml_string_dumper import LiteralString

# =========================================================
# Steps models
# =========================================================


@dataclass
class StepGitHubAction(GithubStepInterface):
    name: str
    uses: str
    id: str | None = None
    if_str: str | None = None
    with_list: dict[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        ret: dict[str, Any] = {"name": self.name}
        if self.id is not None:
            ret["id"] = self.id
        ret["uses"] = self.uses
        if self.if_str is not None:
            ret["if"] = self.if_str
        if self.with_list is not None and len(self.with_list) > 0:
            ret["with"] = self.with_list
        return ret


@dataclass
class StepCheckoutRepositoryWith:
    repository: str | None
    path: str | None
    ref: str | None
    fetch_depth: str | None
    token: str | None

    def to_dict(self) -> dict[str, Any] | None:

        ret: dict[str, Any] = {}

        if self.repository:
            ret["repository"] = self.repository
        if self.path:
            ret["path"] = self.path
        if self.ref:
            ret["ref"] = self.ref
        if self.fetch_depth:
            ret["fetch-depth"] = self.fetch_depth
        if self.token:
            ret["token"] = self.token

        if len(ret.items()) == 0:
            return None
        return ret


@dataclass(frozen=True, slots=True)
class StepCheckoutRepository(GithubStepInterface):
    name: str
    uses: str = "actions/checkout@v6"
    with_step: StepCheckoutRepositoryWith | None = None

    def to_dict(self) -> dict[str, Any]:
        ret: dict[str, Any] = {
            "name": self.name,
            "uses": self.uses,
        }

        with_opt = None
        if self.with_step is not None:
            with_opt = self.with_step.to_dict()

        if with_opt is not None:
            ret["with"] = with_opt

        return ret


@dataclass(frozen=True, slots=True)
class StepRunCommand(GithubStepInterface):
    name: str
    run: list[str]
    id: str | None = None
    if_str: str | None = None
    shell_type: str | None = None
    env: dict[str, str] | None = None  # key value
    working_directory: str | None = None

    def to_dict(self) -> dict[str, Any]:
        step_dict: dict[str, Any] = {
            "name": self.name,
            "run": LiteralString("\n".join(self.run)),
        }

        if self.id is not None:
            step_dict["id"] = self.id

        if self.if_str is not None:
            step_dict["if"] = self.if_str

        if self.shell_type is not None:
            step_dict["shell"] = self.shell_type

        if self.env is not None and len(self.env) > 0:
            step_dict["env"] = self.env

        if self.working_directory is not None:
            step_dict["working-directory"] = self.working_directory

        return step_dict


@dataclass(frozen=True)
class DownloadAllArtifacts(GithubStepInterface):
    artifacts_folder: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": "Download all artifacts",
            "uses": "actions/download-artifact@v8",
            "with": {
                "path": self.artifacts_folder,
            },
        }


@dataclass(frozen=True)
class ShowDownloadedFiles(GithubStepInterface):
    artifacts_folder: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": "Show downloaded files",
            "run": f"find {self.artifacts_folder} -type f",
        }


@dataclass(frozen=True)
class CleanArtifactsFolder(GithubStepInterface):
    artifacts_folder: str
    name: str = "Clean Artifacts Folder"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "run": f"rm -rf {self.artifacts_folder}",
        }


@dataclass(frozen=True)
class CreateGitHubRelease(GithubStepInterface):
    artifacts_folder: str
    if_str: str
    additional_files_list: list[Path]

    def to_dict(self) -> dict[str, Any]:
        # the archives of the artifacts: the packages, the deployments (.zip on Windows)
        extension_files = [f"{self.artifacts_folder}/**/*.tar.gz", f"{self.artifacts_folder}/**/*.zip"]
        for f in self.additional_files_list:
            extension_files.append(f"{f.as_posix()}")

        ret: dict[str, Any] = {
            "name": "Create GitHub Release",
            "uses": "softprops/action-gh-release@v3",
            "with": {
                "files": LiteralString("\n".join(extension_files)),
                # a release candidate (a tag with -rc) is a pre-release: never shown as the latest release
                "prerelease": "${{ contains(github.ref_name, '-rc') }}",
            },
        }
        ret["if"] = self.if_str

        return ret


@dataclass(
    frozen=True,
)
class StepGitHubUploadArtifacts(GithubStepInterface):
    name: str
    with_name: str
    with_path: list[str]
    uses: str = "actions/upload-artifact@v7"
    # overwrite an existing artifact with the same name in the same workflow run.
    overwrite: bool = True
    if_str: str | None = None
    # warn (the action's default), error or ignore
    if_no_files_found: str | None = None

    def to_dict(self) -> dict[str, Any]:
        with_dict: dict[str, Any] = {
            "name": self.with_name,
            "path": LiteralString("\n".join(self.with_path)),
        }

        if self.overwrite:
            with_dict["overwrite"] = True

        if self.if_no_files_found is not None:
            with_dict["if-no-files-found"] = self.if_no_files_found

        step_dict: dict[str, Any] = {"name": self.name}
        if self.if_str is not None:
            step_dict["if"] = self.if_str
        step_dict["uses"] = self.uses
        step_dict["with"] = with_dict
        return step_dict
