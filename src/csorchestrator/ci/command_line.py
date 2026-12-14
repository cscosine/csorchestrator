"""``csorchestrator-ci``: a piece of a release's work (``ci.release_work``) as a command, every value on its line. A
generated workflow holds the whole command: the recipe is not read on the runner.

    csorchestrator-ci provide --variant <id> --workspace _csw --providers <JSON>
    csorchestrator-ci system --variant <id> --workspace _csw --apt libomp-dev ...
    csorchestrator-ci quality --repo fmt --variant <id> --source _csw/src/fmt --checks tidy sanitize ...
    csorchestrator-ci package --project libs --version 1.2.0 --repo fmt ...
    csorchestrator-ci deployment --project libs --version 1.2.0 --repo app --name app ...
    csorchestrator-ci record --project libs --version 1.2.0 --variant <id> --source fmt v12 _csw/src/fmt ...
    csorchestrator-ci release --expected <JSON> ...

``words`` writes the command of a piece of work, ``work_of`` reads it back: side by side, each the other's inverse.
"""

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import TextIO, assert_never

from csorchestrator.ci.deployment_work import DeploymentWork, make_deployment
from csorchestrator.ci.provide_work import ProvideWork, make_provide
from csorchestrator.ci.quality_work import QualityWork, make_quality
from csorchestrator.ci.release_work import (
    PackageWork,
    RecordWork,
    ReleaseWork,
    Said,
    SourceFolder,
    make_package,
    make_record,
    make_release,
)
from csorchestrator.ci.system_work import SystemWork, make_system
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.package import Deployment
from csorchestrator.domain.providing import wanted_data, wanted_from_data
from csorchestrator.domain.quality import Check
from csorchestrator.domain.release import Where, expected_data, expected_from_data
from csorchestrator.domain.result import Result
from csorchestrator.foundation.cancel import CancellationToken

PROGRAM = "csorchestrator-ci"
PROVIDE, SYSTEM, QUALITY = "provide", "system", "quality"
PACKAGE, DEPLOYMENT, RECORD, RELEASE = "package", "deployment", "record", "release"
PROVIDERS = "CSORCHESTRATOR_PROVIDERS"
"""The environment variable ``--providers`` is read from when it is not given: a workflow's step (JSON in the arguments
of a Windows program does not always arrive as written)."""
SUMMARY, ON_GITHUB = "GITHUB_STEP_SUMMARY", "GITHUB_ACTIONS"
"""GitHub's environment variables: the file of the job's summary; ``true`` on a runner."""
Work = ProvideWork | SystemWork | QualityWork | PackageWork | DeploymentWork | RecordWork | ReleaseWork


def words(work: Work) -> list[str]:
    """The command of ``work``."""
    match work:
        case ProvideWork():
            found = [PROVIDE, "--variant", work.wanted.variant.name, "--workspace", str(work.workspace)]
            found += ["--providers", json.dumps(wanted_data([work.wanted]))]
        case SystemWork():
            found = [SYSTEM, "--variant", work.variant, "--workspace", str(work.workspace)]
            if work.apt:
                found += ["--apt", *work.apt]
        case QualityWork():
            found = [QUALITY, "--repo", work.repo, "--variant", work.variant]
            found += ["--source", str(work.source), "--build", str(work.build)]
            found += ["--checks", *(c.value for c in work.checks)]
            if work.clang_tidy is not None:
                found += ["--clang-tidy", work.clang_tidy]
            if work.tools is not None:
                found += ["--tools", str(work.tools)]
        case PackageWork():
            found = [PACKAGE, "--project", work.project, "--version", work.version, "--repo", work.repo]
            found += ["--part", work.part, "--configurations", *(c.name for c in work.configurations)]
            found += ["--install", str(work.install), "--out", str(work.out)]
            if work.package_version is not None:
                found += ["--package-version", work.package_version]
        case DeploymentWork():
            found = [DEPLOYMENT, "--project", work.project, "--version", work.version]
            found += ["--repo", work.deployment.repo, "--name", work.deployment.name, "--part", work.part]
            found += ["--configurations", *(c.name for c in work.configurations)]
            found += ["--build", str(work.build), "--out", str(work.out)]
        case RecordWork():
            found = [RECORD, "--where", work.where.value, "--project", work.project, "--version", work.version]
            found += ["--variant", work.variant, "--folder", str(work.folder)]
            if work.packages is not None:
                found += ["--packages", *work.packages]
            if work.deployments is None:
                found += ["--every-deployment"]
            elif work.deployments:
                found += ["--deployments", *work.deployments]
            if work.deploy is not None:
                found += ["--deploy", str(work.deploy)]
            if work.cscmake is not None:
                found += ["--cscmake", work.cscmake]
            for source in work.sources:
                if source.ref is not None:
                    found += ["--source", source.repo, source.ref, str(source.folder)]
                else:
                    found += ["--project-source", source.repo, str(source.folder)]
        case ReleaseWork():
            found = [RELEASE, "--where", work.where.value, "--parts", str(work.parts), "--out", str(work.out)]
            found += ["--expected", json.dumps(expected_data(work.expected))]
        case _:  # pragma: no cover - mypy proves every kind is matched
            assert_never(work)
    return [PROGRAM, *found]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROGRAM, description="The work of a release, as a generated workflow runs it.", allow_abbrev=False
    )
    commands = parser.add_subparsers(dest="command", required=True)
    provide = commands.add_parser(PROVIDE, help="the providers' packages of a variant, from their GitHub releases")
    provide.add_argument("--variant", required=True)
    provide.add_argument("--workspace", required=True, type=PurePosixPath, metavar="FOLDER")
    said = f"what each variant takes (default: {PROVIDERS} of the environment)"
    provide.add_argument("--providers", default=os.environ.get(PROVIDERS), metavar="JSON", help=said)
    system = commands.add_parser(SYSTEM, help="install the system packages of a variant, its providers' too (sudo)")
    system.add_argument("--variant", required=True)
    system.add_argument("--workspace", required=True, type=PurePosixPath, metavar="FOLDER")
    system.add_argument("--apt", nargs="*", default=[], metavar="PACKAGE", help="the project's own")
    quality = commands.add_parser(QUALITY, help="the quality checks of a built repository")
    quality.add_argument("--repo", required=True)
    quality.add_argument("--variant", required=True)
    quality.add_argument("--source", required=True, type=PurePosixPath, metavar="FOLDER")
    quality.add_argument("--build", required=True, type=PurePosixPath, metavar="FOLDER")
    quality.add_argument("--checks", required=True, nargs="+", type=Check, choices=list(Check))
    quality.add_argument("--clang-tidy", metavar="VERSION", help="of the check tidy, exactly this one")
    quality.add_argument("--tools", type=PurePosixPath, metavar="FOLDER", help="where to look for it before the PATH")
    package = commands.add_parser(PACKAGE, help="an install folder as a package of a release")
    deployment = commands.add_parser(DEPLOYMENT, help="the archives of a deployment a build made")
    record = commands.add_parser(RECORD, help="a variant's part of the manifest, of its packages and sources")
    release = commands.add_parser(RELEASE, help="the manifest and the archives, of the variants' parts")
    for command in (package, deployment, record):
        command.add_argument("--project", required=True)
        command.add_argument("--version", required=True, help="the release's")
    for command in (record, release):
        command.add_argument("--where", required=True, type=Where, choices=list(Where), help="where it runs")
    for command in (package, deployment):
        command.add_argument("--repo", required=True)
        command.add_argument("--part", required=True, help="the variant, or the system of a headers package")
        command.add_argument("--configurations", required=True, nargs="+", metavar="NAME")
        command.add_argument("--out", required=True, type=PurePosixPath, metavar="FOLDER")
    package.add_argument("--install", required=True, type=PurePosixPath, metavar="FOLDER")
    package.add_argument("--package-version", help="the package's own (default: read from its CMake version file)")
    deployment.add_argument("--name", required=True, help="cs_deployment's")
    deployment.add_argument("--build", required=True, type=PurePosixPath, metavar="FOLDER")
    record.add_argument("--variant", required=True)
    record.add_argument("--folder", required=True, type=PurePosixPath, help="the variant's part: its packages")
    record.add_argument("--packages", nargs="*", metavar="REPO", help="default: every one in the folder")
    deployed = record.add_mutually_exclusive_group()
    deployed.add_argument("--deployments", nargs="+", default=[], metavar="NAME")
    deployed.add_argument("--every-deployment", action="store_true", help="every one in the folder")
    record.add_argument("--deploy", type=PurePosixPath, metavar="FOLDER", help="warn of those there and not named")
    record.add_argument("--cscmake", metavar="REF")
    record.add_argument("--source", nargs=3, action="append", default=[], metavar=("REPO", "REF", "FOLDER"))
    record.add_argument(
        "--project-source", nargs=2, action="append", default=[], metavar=("REPO", "FOLDER"), help="its ref from git"
    )
    release.add_argument("--expected", required=True, metavar="JSON", help="the packages and variants of the release")
    release.add_argument("--parts", required=True, type=PurePosixPath, help="the folder of the variants' parts")
    release.add_argument("--out", required=True, type=PurePosixPath, metavar="FOLDER")
    return parser


def work_of(argv: Sequence[str] | None) -> Result[Work]:
    """The work a command line says (without the program's name)."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == PROVIDE:
        if args.providers is None:
            parser.error(f"--providers, or {PROVIDERS} in the environment")
        wanted = wanted_from_data(json.loads(args.providers), args.variant)
        if wanted.value is None:
            return Result.failure(wanted.diagnostics)
        return Result.success(ProvideWork(wanted=wanted.value, workspace=args.workspace))
    if args.command == SYSTEM:
        return Result.success(SystemWork(variant=args.variant, workspace=args.workspace, apt=tuple(args.apt)))
    if args.command == QUALITY:
        return Result.success(
            QualityWork(
                repo=args.repo,
                variant=args.variant,
                source=args.source,
                build=args.build,
                checks=tuple(args.checks),
                clang_tidy=args.clang_tidy,
                tools=args.tools,
            )
        )
    if args.command == PACKAGE:
        return Result.success(
            PackageWork(
                project=args.project,
                version=args.version,
                repo=args.repo,
                part=args.part,
                configurations=tuple(Configuration(c) for c in args.configurations),
                install=args.install,
                out=args.out,
                package_version=args.package_version,
            )
        )
    if args.command == DEPLOYMENT:
        return Result.success(
            DeploymentWork(
                project=args.project,
                version=args.version,
                deployment=Deployment(args.name, args.repo),
                part=args.part,
                configurations=tuple(Configuration(c) for c in args.configurations),
                build=args.build,
                out=args.out,
            )
        )
    if args.command == RECORD:
        asked = [SourceFolder(repo, PurePosixPath(folder), ref) for repo, ref, folder in args.source]
        own = [SourceFolder(repo, PurePosixPath(folder)) for repo, folder in args.project_source]
        return Result.success(
            RecordWork(
                project=args.project,
                version=args.version,
                variant=args.variant,
                packages=tuple(args.packages) if args.packages is not None else None,
                sources=(*asked, *own),
                folder=args.folder,
                where=args.where,
                cscmake=args.cscmake,
                deployments=None if args.every_deployment else tuple(args.deployments),
                deploy=args.deploy,
            )
        )
    expected = expected_from_data(json.loads(args.expected))
    if expected.value is None:
        return Result.failure(expected.diagnostics)
    return Result.success(ReleaseWork(expected=expected.value, parts=args.parts, out=args.out, where=args.where))


def do(work: Work, token: CancellationToken, say: Callable[[str], object]) -> Result[Said]:
    """``say``: the lines of a long piece of work, as they come; the others' are in the result."""
    match work:
        case ProvideWork():
            done = make_provide(work, token, say)
            return Result.success((), done.diagnostics) if done.ok else Result.failure(done.diagnostics)
        case SystemWork():
            installed = make_system(work, token, say)
            return Result.success((), installed.diagnostics) if installed.ok else Result.failure(installed.diagnostics)
        case QualityWork():
            summary = os.environ.get(SUMMARY)
            checked = make_quality(work, token, say, Path(summary) if summary else None)
            return Result.success((), checked.diagnostics) if checked.ok else Result.failure(checked.diagnostics)
        case PackageWork():
            return make_package(work)
        case DeploymentWork():
            return make_deployment(work)
        case RecordWork():
            return make_record(work, token)
        case ReleaseWork():
            return make_release(work)
        case _:  # pragma: no cover - mypy proves every kind is matched
            assert_never(work)


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None, err: TextIO | None = None) -> int:
    """0: done; 1: not, each problem on ``err`` (2: a wrong command line)."""
    out, err = out or sys.stdout, err or sys.stderr
    work = work_of(argv)
    if work.value is None:
        _tell(work.diagnostics, err)
        return 1
    done = do(work.value, CancellationToken(), lambda line: print(line, file=out, flush=True))
    if done.value:
        print("\n".join(done.value), file=out, flush=True)
    _tell(done.diagnostics, err)
    return 0 if done.value is not None else 1


def _tell(diagnostics: Sequence[Diagnostic], err: TextIO) -> None:
    for d in diagnostics:
        print(f"{d.level.value}: {d.message} [{d.code}]" + (f"\n  hint: {d.hint}" if d.hint else ""), file=err)
        if d.level is Level.WARNING and os.environ.get(ON_GITHUB) == "true":
            print(f"::warning::{d.message}", file=err)  # on the page of the run


def entry() -> None:
    """The ``csorchestrator-ci`` console script."""
    sys.exit(main())
