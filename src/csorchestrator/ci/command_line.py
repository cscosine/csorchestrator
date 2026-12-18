"""``csorchestrator-ci``: a piece of a release's work (``ci.release_work``) as a command, every value on its line. A
generated workflow holds the whole command: the recipe is not read on the runner.

    csorchestrator-ci provide --variant <id> --workspace _csw --providers <JSON>
    csorchestrator-ci system --variant <id> --workspace _csw --apt libomp-dev ... --software <JSON>
    csorchestrator-ci quality --repo fmt --variant <id> --source _csw/src/fmt --checks tidy sanitize ...
    csorchestrator-ci package --project libs --version 1.2.0 --repo fmt ...
    csorchestrator-ci deployment --project libs --version 1.2.0 --repo app --name app ...
    csorchestrator-ci consumer --name sample --variant <id> --source _csw/src/libs/sample ... --providers <JSON>
    csorchestrator-ci smoke --deployment app --archives _csw/release/<id>/deployments/app ... -- bin/app --smoke
    csorchestrator-ci record --project libs --version 1.2.0 --variant <id> --source fmt v12 _csw/src/fmt ...
    csorchestrator-ci release --expected <JSON> ...
    csorchestrator-ci stamp --release _csw/release/libs-1.2.0 --version 1.2.0-rc2 --out ...
    csorchestrator-ci promote --project libs --version 1.2.0 --repository https://github.com/org/libs --out ...

It is not for a person, nor for a workflow written by hand: its options may change in any version. A generated
workflow installs the csorchestrator its commands are written for (``InstallFrom``).

``words`` writes the command of a piece of work, ``work_of`` reads it back: side by side, each the other's inverse.
"""

import argparse
import json
import os
import shlex
import sys
from collections.abc import Callable, Sequence
from pathlib import Path, PurePath, PurePosixPath
from typing import Any, TextIO, assert_never

from csorchestrator.ci.consumer_work import ConsumerWork, OwnPackage, make_consumer
from csorchestrator.ci.deployment_work import DeploymentWork, make_deployment
from csorchestrator.ci.promote_work import PromoteWork, StampWork, make_promote, make_stamp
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
from csorchestrator.ci.smoke_work import SmokeWork, make_smoke
from csorchestrator.ci.summary import add, failed_text
from csorchestrator.ci.system_work import SystemWork, make_system, software_data, software_of
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.package import Deployment
from csorchestrator.domain.providing import wanted_data, wanted_from_data
from csorchestrator.domain.quality import Check
from csorchestrator.domain.release import Where, expected_data, expected_from_data
from csorchestrator.domain.result import Result
from csorchestrator.domain.smoke import AnyAssessor, Assessor, FileWritten, OpenGL, OutputHas
from csorchestrator.foundation.cancel import CancellationToken

PROGRAM = "csorchestrator-ci"
PROVIDE, SYSTEM, QUALITY = "provide", "system", "quality"
PACKAGE, DEPLOYMENT, RECORD, RELEASE = "package", "deployment", "record", "release"
STAMP, PROMOTE = "stamp", "promote"
SMOKE, COMMAND, ANY = "smoke", "--", "any"
CONSUMER = "consumer"
PROVIDERS = "CSORCHESTRATOR_PROVIDERS"
"""The environment variable ``--providers`` is read from when it is not given: a workflow's step (JSON in the arguments
of a Windows program does not always arrive as written)."""
SOFTWARE = "CSORCHESTRATOR_SOFTWARE"
"""As ``PROVIDERS``, for ``--software``."""
SUMMARY, ON_GITHUB = "GITHUB_STEP_SUMMARY", "GITHUB_ACTIONS"
"""GitHub's environment variables: the file of the job's summary; ``true`` on a runner."""
Work = (
    ProvideWork
    | SystemWork
    | QualityWork
    | PackageWork
    | DeploymentWork
    | ConsumerWork
    | SmokeWork
    | RecordWork
    | ReleaseWork
    | StampWork
    | PromoteWork
)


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
            if work.software:
                found += ["--software", json.dumps(software_data({work.variant: work.software}))]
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
        case ConsumerWork():
            found = [CONSUMER, "--where", work.where.value, "--name", work.name, "--variant", work.variant]
            found += ["--project", work.project, "--version", work.version, "--source", str(work.source)]
            for place, folder in work.checkouts:
                found += ["--checkout", str(place), str(folder)]
            for package in work.packages:
                made = [str(package.released)] if package.released is not None else []
                found += ["--package", package.name, str(package.install), *made]
            for command in work.commands:
                found += ["--run", shlex.join(command)]
            found += ["--configurations", *(c.name for c in work.configurations), "--build", str(work.build)]
            if work.deployments:
                found += ["--deployments", *work.deployments]
            found += ["--out", str(work.out), "--root", str(work.root), "--workspace", str(work.workspace)]
            if work.compiler:
                found += ["--compiler", *work.compiler]
            if work.apt:
                found += ["--apt", *work.apt]
            if work.wanted is not None:
                found += ["--providers", json.dumps(wanted_data([work.wanted]))]
        case SmokeWork():
            found = [SMOKE, "--where", work.where.value, "--deployment", work.deployment]
            found += ["--archives", str(work.archives), "--project", str(work.project)]
            found += ["--workspace", str(work.workspace), *(("--clean-machine",) if work.clean else ())]
            found += [] if work.here else ["--not-here"]
            found += ["--exit-code", ANY if work.exit_code is None else str(work.exit_code)]
            found += ["--timeout", f"{work.timeout:g}"]
            if not work.clean_environment:
                found += ["--whole-environment"]
            for name, value in work.environment:
                found += [f"--env={name}={value}"]
            for name, value in work.clean_variables:
                found += [f"--clean-machine-env={name}={value}"]
            for file in work.files:
                found += ["--file", file]
            for name in work.apt:
                found += ["--apt", name]
            if work.display:
                found += ["--display"]
            if work.software_opengl is not None:
                found += ["--software-opengl", work.software_opengl]
            for assessor in work.assessors:
                match assessor:
                    case Assessor(file, function):
                        found += ["--assessor", file, function]
                    case OutputHas(text):
                        found += [f"--expect-output={text}"]
                    case FileWritten(name):
                        found += [f"--expect-file={name}"]
                    case OpenGL(major, minor):
                        found += ["--expect-opengl", str(major), str(minor)]
                    case _:  # pragma: no cover - mypy proves every kind is matched
                        assert_never(assessor)
            found += [COMMAND, *work.command]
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
        case StampWork():
            found = [STAMP, "--release", str(work.release), "--version", work.version, "--out", str(work.out)]
            found += [*_repository(work.repository), *_notes(work.notes)]
        case PromoteWork():
            found = [PROMOTE, "--project", work.project, "--version", work.version]
            found += [*_repository(work.repository), "--out", str(work.out), *_notes(work.notes)]
        case _:  # pragma: no cover - mypy proves every kind is matched
            assert_never(work)
    return [PROGRAM, *found]


def _repository(url: str | None) -> list[str]:
    return ["--repository", url] if url is not None else []


def _notes(file: PurePath | None) -> list[str]:
    return ["--notes", str(file)] if file is not None else []


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        description="The work of a release, as a generated workflow runs it; its options may change in any version.",
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    provide = commands.add_parser(PROVIDE, help="the providers' packages of a variant, from their GitHub releases")
    provide.add_argument("--variant", required=True)
    provide.add_argument("--workspace", required=True, type=PurePosixPath, metavar="FOLDER")
    said = f"what each variant takes (default: {PROVIDERS} of the environment)"
    provide.add_argument("--providers", default=os.environ.get(PROVIDERS), metavar="JSON", help=said)
    system = commands.add_parser(SYSTEM, help="install what a variant needs of the system, its providers' too (sudo)")
    system.add_argument("--variant", required=True)
    system.add_argument("--workspace", required=True, type=PurePosixPath, metavar="FOLDER")
    system.add_argument("--apt", nargs="*", default=[], metavar="PACKAGE", help="the project's own")
    said = f"the project's own software, with its scripts (default: {SOFTWARE} of the environment, or none)"
    system.add_argument("--software", default=os.environ.get(SOFTWARE), metavar="JSON", help=said)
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
    consumer = commands.add_parser(CONSUMER, help="build a folder as a user of the packages, on a clean machine")
    for option in ("--name", "--variant", "--project", "--version"):
        consumer.add_argument(option, required=True)
    for option in ("--source", "--build", "--out", "--root", "--workspace"):
        consumer.add_argument(option, required=True, type=PurePosixPath, metavar="FOLDER")
    consumer.add_argument("--checkout", nargs=2, action="append", default=[], metavar=("PLACE", "FOLDER"))
    said = "NAME INSTALLED [RELEASED]: the folders of its install and of its archive"
    consumer.add_argument("--package", nargs="+", action="append", default=[], help=said)
    consumer.add_argument("--run", action="append", default=[], metavar="COMMAND", help="of its build, in order")
    consumer.add_argument("--configurations", required=True, nargs="+", metavar="NAME")
    consumer.add_argument("--deployments", nargs="+", default=[], metavar="NAME")
    consumer.add_argument("--compiler", nargs="*", default=[], metavar="PACKAGE", help="of Ubuntu")
    consumer.add_argument("--apt", nargs="*", default=[], metavar="PACKAGE", help="what it needs of the system")
    said = f"what each variant takes (default: {PROVIDERS} of the environment, or nothing)"
    consumer.add_argument("--providers", default=os.environ.get(PROVIDERS), metavar="JSON", help=said)
    smoke = commands.add_parser(SMOKE, help="start a program of a deployment, from its archives, and check it")
    smoke.epilog = "then -- and the program with its arguments"
    smoke.add_argument("--deployment", required=True)
    smoke.add_argument("--archives", required=True, type=PurePosixPath, metavar="FOLDER")
    smoke.add_argument("--project", required=True, type=PurePosixPath, metavar="FOLDER", help="of its files")
    smoke.add_argument("--workspace", required=True, type=PurePosixPath, metavar="FOLDER")
    smoke.add_argument("--clean-machine", action="store_true", help="then on a clean machine too")
    smoke.add_argument("--not-here", action="store_true", help="on the clean machine only")
    smoke.add_argument("--clean-machine-env", action="append", default=[], type=_variable, metavar="NAME=VALUE")
    smoke.add_argument("--exit-code", default="0", type=_exit_code, help=f"the one expected, or {ANY}")
    smoke.add_argument("--timeout", required=True, type=float, metavar="SECONDS")
    smoke.add_argument("--whole-environment", action="store_true", help="the caller's, not a clean one")
    smoke.add_argument("--env", action="append", default=[], type=_variable, metavar="NAME=VALUE")
    smoke.add_argument("--file", action="append", default=[], help="of the project, copied for the program")
    smoke.add_argument("--apt", action="append", default=[], metavar="PACKAGE")
    smoke.add_argument("--display", action="store_true", help="on a screen, a virtual one without a session")
    smoke.add_argument("--software-opengl", metavar="LIBRARY", help="Mesa's, under this name, on a Windows runner")
    smoke.set_defaults(assessors=())
    smoke.add_argument("--assessor", nargs=2, metavar=("FILE", "FUNCTION"), action=_Assessors, make=Assessor)
    smoke.add_argument("--expect-output", nargs=1, metavar="TEXT", action=_Assessors, make=OutputHas)
    smoke.add_argument("--expect-file", nargs=1, metavar="NAME", action=_Assessors, make=FileWritten)
    smoke.add_argument("--expect-opengl", nargs=2, type=int, metavar=("MAJOR", "MINOR"), action=_Assessors, make=OpenGL)
    record = commands.add_parser(RECORD, help="a variant's part of the manifest, of its packages and sources")
    release = commands.add_parser(RELEASE, help="the manifest and the archives, of the variants' parts")
    stamp = commands.add_parser(STAMP, help="an assembled release, as a candidate of its version")
    promote = commands.add_parser(PROMOTE, help="a final release, from the last candidate published on its commit")
    for command in (stamp, promote):
        command.add_argument("--notes", type=PurePosixPath, metavar="FILE", help="write the release's notes here")
    for command in (package, deployment, record, promote):
        command.add_argument("--project", required=True)
        command.add_argument("--version", required=True, help="the release's")
    for command in (record, release, smoke, consumer):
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
    stamp.add_argument("--release", required=True, type=PurePosixPath, metavar="FOLDER", help="the one assembled")
    stamp.add_argument("--version", required=True, help="the candidate's")
    stamp.add_argument("--out", required=True, type=PurePosixPath, metavar="FOLDER")
    stamp.add_argument("--repository", metavar="URL", help="the project's, for the links of --notes (needed by it)")
    promote.add_argument("--repository", required=True, metavar="URL", help="the project's; its providers' beside it")
    promote.add_argument("--out", required=True, type=PurePosixPath, metavar="FOLDER")
    return parser


class _Assessors(argparse.Action):
    """The options that say an assessor, each made of its values: in one list, in the order said."""

    def __init__(self, *, make: Callable[..., AnyAssessor], **more: Any) -> None:
        super().__init__(**{**more, "dest": "assessors", "default": argparse.SUPPRESS})
        self._make = make

    def __call__(self, _: object, namespace: argparse.Namespace, values: Any, option: str | None = None) -> None:
        namespace.assessors = (*namespace.assessors, self._make(*values))


def _exit_code(text: str) -> int | None:
    return None if text == ANY else int(text)


def _variable(text: str) -> tuple[str, str]:
    name, equals, value = text.partition("=")
    if not name or not equals:
        raise ValueError(text)
    return name, value


def work_of(argv: Sequence[str] | None) -> Result[Work]:
    """The work a command line says (without the program's name)."""
    parser = _parser()
    said = list(sys.argv[1:] if argv is None else argv)
    program: list[str] = []
    if said[:1] == [SMOKE] and COMMAND in said:  # the program's own arguments: not for argparse
        at = said.index(COMMAND)
        said, program = said[:at], said[at + 1 :]
    args = parser.parse_args(said)
    if args.command == SMOKE:
        if not program:
            parser.error(f"{SMOKE}: {COMMAND} and the program to start")
        return Result.success(
            SmokeWork(
                deployment=args.deployment,
                command=tuple(program),
                archives=args.archives,
                project=args.project,
                workspace=args.workspace,
                where=args.where,
                here=not args.not_here,
                clean=args.clean_machine,
                clean_variables=tuple(args.clean_machine_env),
                exit_code=args.exit_code,
                timeout=args.timeout,
                clean_environment=not args.whole_environment,
                environment=tuple(args.env),
                files=tuple(args.file),
                apt=tuple(args.apt),
                display=args.display,
                software_opengl=args.software_opengl,
                assessors=args.assessors,
            )
        )
    if args.command == CONSUMER:
        taken = wanted_from_data(json.loads(args.providers), args.variant) if args.providers else None
        if taken is not None and taken.value is None:
            return Result.failure(taken.diagnostics)
        if any(len(said) not in (2, 3) for said in args.package):
            parser.error("--package NAME INSTALLED [RELEASED]")
        return Result.success(
            ConsumerWork(
                name=args.name,
                variant=args.variant,
                project=args.project,
                version=args.version,
                source=args.source,
                checkouts=tuple((PurePosixPath(place), PurePosixPath(folder)) for place, folder in args.checkout),
                packages=tuple(OwnPackage(name, *(PurePosixPath(f) for f in places)) for name, *places in args.package),
                commands=tuple(tuple(shlex.split(command)) for command in args.run),
                configurations=tuple(Configuration(c) for c in args.configurations),
                build=args.build,
                deployments=tuple(args.deployments),
                out=args.out,
                root=args.root,
                workspace=args.workspace,
                where=args.where,
                compiler=tuple(args.compiler),
                apt=tuple(args.apt),
                wanted=taken.value if taken is not None else None,
            )
        )
    if args.command == PROVIDE:
        if args.providers is None:
            parser.error(f"--providers, or {PROVIDERS} in the environment")
        wanted = wanted_from_data(json.loads(args.providers), args.variant)
        if wanted.value is None:
            return Result.failure(wanted.diagnostics)
        return Result.success(ProvideWork(wanted=wanted.value, workspace=args.workspace))
    if args.command == SYSTEM:
        software = software_of(json.loads(args.software) if args.software else [], args.variant)
        if software.value is None:
            return Result.failure(software.diagnostics)
        return Result.success(
            SystemWork(variant=args.variant, workspace=args.workspace, apt=tuple(args.apt), software=software.value)
        )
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
    if args.command == STAMP:
        if args.notes is not None and args.repository is None:
            parser.error("--notes needs --repository")
        return Result.success(
            StampWork(
                release=args.release,
                version=args.version,
                out=args.out,
                notes=args.notes,
                repository=args.repository,
            )
        )
    if args.command == PROMOTE:
        return Result.success(
            PromoteWork(
                project=args.project,
                version=args.version,
                repository=args.repository,
                out=args.out,
                notes=args.notes,
            )
        )
    expected = expected_from_data(json.loads(args.expected))
    if expected.value is None:
        return Result.failure(expected.diagnostics)
    return Result.success(ReleaseWork(expected=expected.value, parts=args.parts, out=args.out, where=args.where))


def do(work: Work, token: CancellationToken, say: Callable[[str], object]) -> Result[Said]:
    """``say``: the lines of a long piece of work, as they come; the others' are in the result."""
    said = os.environ.get(SUMMARY)
    summary = Path(said) if said else None
    match work:
        case ProvideWork():
            done = make_provide(work, token, say)
            return Result.success((), done.diagnostics) if done.ok else Result.failure(done.diagnostics)
        case SystemWork():
            installed = make_system(work, token, say)
            return Result.success((), installed.diagnostics) if installed.ok else Result.failure(installed.diagnostics)
        case QualityWork():
            checked = make_quality(work, token, say, summary)
            return Result.success((), checked.diagnostics) if checked.ok else Result.failure(checked.diagnostics)
        case ConsumerWork():
            made = make_consumer(work, token, say)
            if summary is not None and not made.ok:
                add(summary, failed_text(f"Consumer {work.name}", made.errors))
            return Result.success((), made.diagnostics) if made.ok else Result.failure(made.diagnostics)
        case SmokeWork():
            tried = make_smoke(work, token, say)
            if summary is not None and not tried.ok:
                add(summary, failed_text(f"Smoke test of {work.deployment}", tried.errors))
            return Result.success((), tried.diagnostics) if tried.ok else Result.failure(tried.diagnostics)
        case PackageWork():
            return make_package(work)
        case DeploymentWork():
            return make_deployment(work)
        case RecordWork():
            return make_record(work, token)
        case ReleaseWork():
            return make_release(work, summary)
        case StampWork():
            return make_stamp(work)
        case PromoteWork():
            return make_promote(work, token, say, summary)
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
