"""A release made as its generated workflow makes it: its ``csorchestrator-ci`` commands, run in a folder as the
runner's (the workspace in ``_csw``), a folder per job, each variant's part carried to the release job's as the
artifacts do. No recipe there."""

import io
import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from csorchestrator.api.project import Project
from csorchestrator.api.recipe import Recipe
from csorchestrator.application.generate import generate_github
from csorchestrator.application.session import Session
from csorchestrator.backends.github_release import GitHubReleaseCode
from csorchestrator.backends.github_workflow import FromGit, GitHubWorkflowCode
from csorchestrator.ci.command_line import PROGRAM, main
from csorchestrator.domain.profile import OnlyVariants, Profile, Selection, TagTarget
from csorchestrator.domain.release import ReleaseCode, Where, manifest_from_data, record_from_data
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import Variant
from csorchestrator.toolbox.cscmake import RELEASE, BuildFolders, CsCMake
from tests.backends.test_local_release import CLANG, LINUX, _project, _workspace
from tests.ci.test_deployment_work import SUFFIX, made, says

RELEASED = "_csw/release/libs-1.2.0"


def _generate(tmp_path: Path, recipe: Recipe, version: str = "1.0.0", profile: str = "all") -> Result[str]:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    session = Session.open(recipe, project, tmp_path / "ws").value
    assert session is not None
    return generate_github(session, profile, version)


def _entry(job: str, variant: Variant) -> dict[str, str]:
    """The fields of a variant's matrix entry."""
    block = re.search(rf"- (variant: {re.escape(variant.name)}\n(?: {{12}}\w.*\n)*)", job)
    assert block is not None
    return dict(line.strip().split(": ", 1) for line in block[1].splitlines())


def _runs(condition: str, entry: dict[str, str]) -> bool:
    """Whether a step of this ``if`` runs for a matrix entry: a field set or not, or the variants by name."""
    field = re.fullmatch(r"\$\{\{ (!?)matrix\.(\w+) \}\}", condition)
    if field is None:
        return entry["variant"] in condition
    return (entry.get(field[2], "false") != "false") is not bool(field[1])


def _commands(job: str, variant: Variant | None) -> list[list[str]]:
    """The ``csorchestrator-ci`` commands of a job, for a matrix entry, as bash would split them."""
    found = []
    entry = {} if variant is None else _entry(job, variant)
    for step in job.split("\n      - ")[1:]:
        only = re.search(r'if: "?(.*?)"?$', step, re.MULTILINE)
        line = re.search(rf"run: (.*{PROGRAM} .*)$", step, re.MULTILINE)
        if line is None or (only and not _runs(only[1], entry)):
            continue
        command = json.loads(line[1]) if line[1].startswith('"') else line[1]
        for name, value in entry.items():
            command = command.replace(f"${{{{ matrix.{name} }}}}", value)
        block = re.search(r"EXPECTED: \|\n((?: {12}.*\n)+)", step)
        words = [block[1] if block and w == "$EXPECTED" else w for w in shlex.split(command)]
        assert words[0] == PROGRAM and "${{" not in " ".join(words)
        found.append(words[1:])
    return found


def test_the_release_of_a_generated_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recipe = _project(variants=(LINUX, CLANG)).recipe(csorchestrator=FromGit("next"))
    generated = _generate(tmp_path, recipe, "1.0.0.dev0")
    assert generated.value is not None, generated.diagnostics
    build, release = generated.value.split("\n  release:\n")
    assert "pip install 'csorchestrator @ git+https://github.com/cscosine/csorchestrator.git@next'" in build
    assert "Checkout the project" not in generated.value  # neither the recipe nor the project on the runner

    def run(runner: Path, command: list[str]) -> tuple[int, str]:
        monkeypatch.chdir(runner)
        out = io.StringIO()
        return main(command, out=out, err=out), out.getvalue()

    linux, clang, merged = (tmp_path / name for name in ("linux", "clang", "merged"))
    _workspace(linux).rename(linux / "_csw")
    shutil.copytree(linux, clang)  # the same commits, as a checkout of the same ref
    (clang / "_csw/install" / LINUX.name).rename(clang / "_csw/install" / CLANG.name)
    merged.mkdir()
    made = {}
    for variant, runner in ((LINUX, linux), (CLANG, clang)):
        commands = _commands(build, variant)
        made[variant] = [c[0] for c in commands]
        for command in commands:
            code, said = run(runner, command)
            assert code == 0, said
        part = Path("_csw/release") / variant.name
        shutil.copytree(runner / part, merged / part)
    assert made == {LINUX: ["package", "package", "record"], CLANG: ["package", "record"]}  # headers: once per system
    assert build.count("name: Write variant manifest") == 1  # the packages made there, whichever the variant
    assert build.count("name: Package eigen3 (headers)") == 1 and _entry(build, LINUX)["headers"] == "linux"
    (command,) = _commands(release, None)
    code, said = run(merged, command)
    assert code == 0, said
    data = json.loads((merged / RELEASED / "libs-1.2.0.csOrchestratorManifest").read_text())
    manifest = manifest_from_data(data).value
    assert manifest is not None and manifest.store is Where.GITHUB and not manifest.missing
    assert [r.built.where for r in manifest.variants.values()] == [Where.GITHUB] * 2
    sources = manifest.variants[LINUX.name].sources
    assert (sources["fmt"].ref, sources["eigen3"].ref) == ("v12", "v5")  # as the recipe asks

    shutil.rmtree(clang / "_csw/release" / CLANG.name / "fmt")  # a package not made: the record has it not...
    assert run(clang, _commands(build, CLANG)[-1])[0] == 0
    part = Path("_csw/release") / CLANG.name
    shutil.rmtree(merged / part)
    shutil.copytree(clang / part, merged / part)
    code, said = run(merged, command)
    assert code == 1 and ReleaseCode.PACKAGE_MISSING in said  # ... the release says it

    shutil.rmtree(merged / "_csw/release" / CLANG.name)  # strict on GitHub: every variant
    code, said = run(merged, command)
    assert code == 1 and ReleaseCode.VARIANT_MISSING in said


def test_a_deployment_in_a_generated_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One step for every variant, short build folders too; its archive in the record, one not named a warning."""
    project = Project("libs", variants=(LINUX, CLANG), git="https://github.com/org", version="1.2.0")
    project.repo("csCMake", ref="v1.4.0")
    project.repo("fmt", ref="v12").build(CsCMake(RELEASE, folders=BuildFolders.SHORT)).deployment("app")
    text = _generate(tmp_path, project.recipe()).value
    assert text is not None
    build = text.split("\n  release:\n")[0]
    assert build.count("name: Archive deployment app") == 1
    deployment, record = _commands(build, CLANG)
    runner = tmp_path / "runner"
    _workspace(runner).rename(runner / "_csw")
    deploy = runner / "_csw/deploy" / CLANG.name / "fmt"
    says(runner / deployment[deployment.index("--build") + 1] / "release", deploy, ("Release",))
    made(deploy, "Release")
    made(deploy, "Release", name="sample")
    monkeypatch.chdir(runner)
    out = io.StringIO()
    assert main(deployment, out=out, err=out) == 0, out.getvalue()
    assert main(record, out=out, err=out) == 0, out.getvalue()
    assert "fmt makes the deployment sample, which the recipe does not name" in out.getvalue()
    part = runner / "_csw/release" / CLANG.name
    found = record_from_data(json.loads((part / f"libs-1.2.0-{CLANG.name}.csOrchestratorManifestPart").read_text()))
    assert found.value is not None and list(found.value.deployments) == ["app"]
    assert (part / "deployments/app" / f"libs-1.2.0-fmt-app-release-{CLANG.name}{SUFFIX}").is_file()


def test_what_a_workflow_with_a_release_needs(tmp_path: Path) -> None:
    project = _project(variants=(LINUX, CLANG))
    assert [d.code for d in _generate(tmp_path, project.recipe(), "1.0.0.dev0").diagnostics] == [
        GitHubWorkflowCode.NOT_RELEASED
    ]
    only = Selection(target=TagTarget("release"), variants=(OnlyVariants(frozenset({LINUX.name})),))
    partial = project.recipe(profiles=(Profile(name="partial", selections=(only,)),))
    refused = _generate(tmp_path, partial, profile="partial")
    assert refused.value is None and [d.code for d in refused.errors] == [GitHubReleaseCode.VARIANTS]


@pytest.mark.skipif(os.name == "nt", reason="the job runs on Linux; the stand-in of gh is a shell script")
@pytest.mark.parametrize(("version", "pre"), [("1.2.0", []), ("1.2.0-rc1", ["--prerelease"])])
def test_the_release_is_published_by_its_tag(tmp_path: Path, version: str, pre: list[str]) -> None:
    """The publish job: the artifact's files given to ``gh`` (a stand-in that writes what it is told)."""
    project = _project(variants=(LINUX, CLANG))
    project.version = version
    text = _generate(tmp_path, project.recipe()).value
    assert text is not None
    assert f"tags:\n      - v{version}\n" in text
    job = text.split("\n  publish:\n")[1]
    assert f"github.ref == 'refs/tags/v{version}'" in job
    folder = f"_csw/release/libs-{version}"
    assert f"name: libs-{version}\n" in job and f"path: {folder}\n" in job  # what the release job uploads
    run = re.search(r"run: (.*)$", job, re.MULTILINE)
    assert run is not None
    command = json.loads(run[1]) if run[1].startswith('"') else run[1]
    (tmp_path / folder).mkdir(parents=True)
    for name in ("a.tar.gz", "b.csOrchestratorManifest"):
        (tmp_path / folder / name).touch()
    gh = tmp_path / "bin/gh"
    gh.parent.mkdir()
    gh.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}"}
    said = subprocess.run(["bash", "-c", command], cwd=tmp_path, env=env, capture_output=True, text=True, check=True)
    files = [f"{folder}/a.tar.gz", f"{folder}/b.csOrchestratorManifest"]
    create = ["release", "create", f"v{version}", "--verify-tag", "--title", f"libs {version}", "--notes", ""]
    assert said.stdout.split("\n")[:-1] == [*create, *pre, *files]
