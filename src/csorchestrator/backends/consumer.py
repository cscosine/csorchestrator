"""The handlers of ``ConsumerStep``: its work (``ci.consumer_work``) from the step, done here on a developer's machine,
a ``csorchestrator-ci consumer`` in a generated workflow: beside the smoke tests, after the variant's part of the
release is uploaded."""

import re
import shlex
from dataclasses import replace
from pathlib import Path, PurePath, PurePosixPath

from csorchestrator.backends.backend import Places
from csorchestrator.backends.github import WORKSPACE, GitHubContext, RunnerNeed, matrix_field, readable
from csorchestrator.backends.local import LocalContext
from csorchestrator.backends.local_cscmake import read_layout
from csorchestrator.ci.command_line import PROVIDERS, words
from csorchestrator.ci.consumer_work import ConsumerWork, OwnPackage, make_consumer
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.consumer_step import ConsumerStep, ConsumerStepCode
from csorchestrator.domain.cscmake_build import PROJECT_SETUP, RUN, commands
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.packaging import PACKAGE_PREFIX, release_folder
from csorchestrator.domain.plan import Plan, resolve_need
from csorchestrator.domain.platform import Compiler, Host
from csorchestrator.domain.providing import shared, wanted_data
from csorchestrator.domain.release import Where
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Step

COMPILERS = {Compiler.GCC: ("g++",), Compiler.CLANG: ("clang",)}
"""Ubuntu's packages of the compiler of a variant."""
COMPILER = "compiler"
"""The matrix field of those of a variant."""


def consumer_work(
    step: ConsumerStep, plan: Plan, workspace: PurePath, project: PurePath, where: Where
) -> Result[ConsumerWork]:
    variant, out, built = step.variant, step.out, step.build.deploys()
    assert variant is not None and variant.platform is not None  # validate says so before any run
    assert out is not None and built is not None
    steps = {e.step.key: e.step for e in plan.entries}

    def found(step_id: str) -> Step | None:
        key = resolve_need(step_id, step.scope, steps)
        return steps[key] if key is not None else None

    def checkout(step_id: str) -> tuple[PurePosixPath, PurePath]:
        """Its place in a workspace, its folder."""
        source = found(step_id)
        assert isinstance(source, Checkout)  # validate_against says so before any run
        return source.folder, source.local_path or workspace / source.folder

    packages = []
    for repo, build in step.packages:
        made = found(build)
        installed = made.installed() if made is not None else None
        if installed is None:
            message = f"{step.name}: {build!r} installs nothing to take {repo} from"
            return Result.failure([Diagnostic.error(ConsumerStepCode.PACKAGE, message, step=step.key)])
        # on a developer's machine an archive may be an old one: only when this run makes it
        packaged = any(e.step.id == PACKAGE_PREFIX + repo and e.step.scope == step.scope for e in plan.selected)
        released = workspace / release_folder(variant) / repo if packaged or where is Where.GITHUB else None
        packages.append(OwnPackage(repo, workspace / installed.folder, released))
    root = project if step.source.checkout is None else checkout(step.source.checkout)[1]
    planned = commands(step.build, RUN, step.build.configurations(), lambda _: False)
    assert planned is not None  # the run of a build has commands
    linux = variant.platform.host is Host.LINUX
    return Result.success(
        ConsumerWork(
            name=step.name,
            variant=variant.name,
            project=step.project,
            version=step.version,
            source=root / step.source.path,
            checkouts=tuple(checkout(c) for c in step.checkouts),
            packages=tuple(packages),
            commands=tuple(c.words for c in planned),
            configurations=step.build.configurations(),
            build=built.folder,
            deployments=step.deployments,
            out=workspace / out,
            root=project,
            workspace=workspace,
            where=where,
            compiler=COMPILERS[variant.platform.compiler] if linux else (),
            apt=tuple(dict.fromkeys(p.name for p in step.needed.apt)),
            wanted=step.wanted if any(r.packages for r in step.requests) else None,
            folders=step.folders,
        )
    )


def _source_problem(step: ConsumerStep, source: Path) -> Diagnostic | None:
    """Not a csCMake project, or on another layout than the one its place needs."""
    found, expected = read_layout(source), step.build.layout
    if isinstance(found, str):
        return Diagnostic.error(ConsumerStepCode.LAYOUT, f"{step.name}: {found}", step=step.key)
    if found.is_(expected):
        return None
    message = f"{step.name} uses csCMake's {found.name!r} layout: built alone it needs {expected.value!r}"
    hint = f"its {PROJECT_SETUP} includes that one; the names of its build folders: CsCMake(folders=...)"
    return Diagnostic.error(ConsumerStepCode.LAYOUT, message, step=step.key, hint=hint)


def check_consumer(step: Step, places: Places) -> tuple[Diagnostic, ...]:
    """A folder of the project, before anything runs; one of a repository may come in this run."""
    assert isinstance(step, ConsumerStep)
    if step.source.checkout is not None:
        return ()
    if places.project is None:
        return (Diagnostic.error(ConsumerStepCode.LAYOUT, f"{step.name}: no project folder", step=step.key),)
    problem = _source_problem(step, places.project / step.source.path)
    return (problem,) if problem is not None else ()


def run_consumer(step: ConsumerStep, context: LocalContext) -> Result[None]:
    info = context.info
    work = consumer_work(step, info.plan, info.workspace, info.project or info.workspace, Where.LOCAL)
    if work.value is None:
        return Result.failure(work.diagnostics)
    problem = _source_problem(step, Path(work.value.source)) if Path(work.value.source).is_dir() else None
    if problem is not None:
        return Result.failure([problem])
    done = make_consumer(work.value, info.token, context.output)
    return Result(done.value, tuple(replace(d, step=step.key) for d in done.diagnostics))


def consumer_fragment(step: ConsumerStep, context: GitHubContext) -> Result[None]:
    """One step for the variants of each kind of generator: the compiler and the packages of the system are in the
    matrix, what each takes of the providers in the step's environment."""
    info = context.info
    problems = check_consumer(step, Places(workspace=info.workspace, project=info.project)) if info.project else ()
    if problems:
        return Result.failure(problems)
    found = consumer_work(step, info.plan, WORKSPACE, PurePosixPath("."), Where.GITHUB)
    if found.value is None:
        return Result.failure(found.diagnostics)
    work, env = found.value, {}
    same = [e.step for e in info.plan.selected if isinstance(e.step, ConsumerStep) and e.step.id == step.id]
    if work.wanted is not None:
        together = [s.wanted for s in same if shared(s.wanted) == shared(work.wanted)]
        env = {"env": {PROVIDERS: readable(wanted_data(together))}}
    command = shlex.join(words(replace(work, compiler=(), apt=(), wanted=None)))
    field = re.sub(r"[^A-Za-z0-9_]", "_", step.name)
    matrix: dict[str, str] = {}
    if any(s.build.platform is not None and s.build.platform.compiler in COMPILERS for s in same):
        command += f" --compiler {matrix_field(COMPILER)}"  # not quoted: several names, or none
        matrix |= {COMPILER: " ".join(work.compiler)} if work.compiler else {}
    if any(s.needed.apt for s in same):
        command += f" --apt {matrix_field(f'{field}_apt')}"
        matrix |= {f"{field}_apt": " ".join(work.apt)} if work.apt else {}
    kind = "multi-config" if step.build.multi_config else "single-config"
    name = f"Build consumer {step.name} on a clean machine ({kind})"
    needs = {RunnerNeed.CSORCHESTRATOR} | ({RunnerNeed.PROJECT} if step.source.checkout is None else set())
    context.add({"name": name, "shell": "bash", **env, "run": command}, needs=frozenset(needs), matrix=matrix)
    return Result.success(None)
