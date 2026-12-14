"""A whole GitHub workflow from the GitHub backend's fragments (plan S2g-2). Each variant's steps are the setup its
runner needs, the fragments of the steps common to every variant (the checkouts: a runner starts empty), then its
own, in the order of the plan, with its id as ``${{ matrix.variant }}``. One job runs them all, a matrix entry per
variant (its id, its runner, its setups; Linux first, then macOS, Windows), so the workflow grows with the steps of
a variant, not with the number of variants. Variants whose steps differ (a single- and a multi-config generator
configure differently) share the steps they have in common; a step not every variant has runs under an ``if`` (the
generator's kind, ``matrix.multi_config``; a field its fragment brings, ``Fragment.matrix``; or the variants by
name). Native steps (B5) but for csorchestrator's own work: only a job with such a step
(``RunnerNeed.CSORCHESTRATOR``) installs csorchestrator, right before the first one, in the version the recipe names
(``InstallFrom``): after the builds (the Python set up for it is not theirs), but before them when they use the
packages of providers, which csorchestrator downloads. A release is made by a second job, after every variant's,
and published by a third, after it: only in a run of the release's tag (skipped in any other), the only one allowed to
write in the repository. Pushing that tag, the one of the recipe's version, runs the workflow; another tag does not.

The runners: the GitHub-hosted image of each variant's OS, version and architecture (Ubuntu x64 and arm64, macOS
arm64, Windows x64 with the Visual Studio of the variant); CMake, Ninja and the compilers come with the images. A
variant made for a machine of its architecture (``orin``) is built on the generic image (its tests run: the arm64
images have the Orin's instructions). A
Ninja build on Windows needs the Visual Studio developer environment (``cl``, the SDK on the PATH): a setup step,
run where the matrix entry says so. The same table as csCMake's smoke matrix (``tests/smoke/ci_matrix.py``; one
table for both later, plan B11).
"""

import difflib
import json
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from csorchestrator.backends.github import Fragment, JobKind, RunnerNeed, WorkflowStep
from csorchestrator.backends.github_checkout import ACTIONS_CHECKOUT
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.platform import Architecture, CompilerVersion, Generator, Host, OsVersion, Platform
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import PerVariant, Variant

SETUP_MSVC = "TheMrMilchmann/setup-msvc-dev@v4"
COMMON_RUNNER = "ubuntu-latest"
"""The job of a plan without variants (checkouts only)."""
COMMON_JOB = "common"
JOB = "build"
"""The matrix job."""
RELEASE_JOB = "release"
"""The job after every variant's."""
PUBLISH_JOB = "publish"
"""The job after the release's, in a run of its tag."""
SETUP_PYTHON = "actions/setup-python@v6"
PYTHON = "3.14"
"""For csorchestrator on a runner (an image's own may be older than it needs)."""
THE_PROJECT = "."
"""What pip installs for ``FromTheProject``: the job's working folder."""
CSORCHESTRATOR_GIT = "https://github.com/cscosine/csorchestrator.git"
_RELEASED = re.compile(r"(?P<release>\d+\.\d+\.\d+)(?:rc(?P<rc>\d+))?")
MULTI_CONFIG = "multi_config"
"""The matrix field of a multi-config generator (a step only for one kind: its configure)."""
VARIANT = "variant"
RUNNER = "runner"
MATRIX_VARIANT = "${{ matrix.variant }}"
MATRIX_RUNNER = "${{ matrix.runner }}"
HOST_ORDER = (Host.LINUX, Host.MACOS, Host.WINDOWS)
VISUAL_STUDIO_RUNNERS = {
    Generator.VISUAL_STUDIO_2022: "windows-2022",
    Generator.VISUAL_STUDIO_2026: "windows-2025-vs2026",
}
"""A Visual Studio generator: the image that ships that Visual Studio."""
MSVC_RUNNERS = {
    CompilerVersion.MSVC_2022: "windows-2022",
    CompilerVersion.MSVC_2026: "windows-2025-vs2026",
}
"""A Ninja generator on Windows: the image that ships the Visual Studio of the variant's MSVC version."""
NINJA_GENERATORS = (Generator.NINJA, Generator.NINJA_MULTI_CONFIG)


class GitHubWorkflowCode(StrEnum):
    NO_RUNNER = "github.runner"
    NO_PLATFORM = "github.platform"
    NOT_RELEASED = "github.csorchestrator"


class Setup(StrEnum):
    """What a runner may need before the plan's steps: a matrix field each (true where it is needed)."""

    MSVC = "msvc"


SETUP_STEPS: Mapping[Setup, WorkflowStep] = {
    Setup.MSVC: {"name": "Set up Visual Studio environment", "uses": SETUP_MSVC, "with": {"arch": "x64"}},
}


FREE_DISK_LINUX = """\
df -h /
sudo rm -rf /usr/local/lib/android /usr/share/dotnet /usr/share/swift /opt/ghc /usr/local/.ghcup
sudo rm -rf /opt/hostedtoolcache/*  # the folder itself stays: Python is set up in it later
df -h /
"""
FREE_DISK_MACOS = """\
df -h /
sudo rm -rf "${ANDROID_HOME:-$HOME/Library/Android/sdk}"
selected=$(cd "$(xcode-select -p)/../.." && pwd -P)
for xcode in /Applications/Xcode*.app; do
  if [ "$(cd "$xcode" && pwd -P)" != "$selected" ]; then sudo rm -rf "$xcode"; fi
done
xcrun simctl delete all || true
sudo rm -rf "$HOME/Library/Developer/CoreSimulator"
df -h /
"""
FREE_DISK_STEPS: Sequence[WorkflowStep] = tuple(
    {
        "name": f"Free disk space ({system})",
        "if": f"${{{{ runner.os == '{system}' }}}}",
        "shell": "bash",
        "run": run,
    }
    for system, run in (("Linux", FREE_DISK_LINUX), ("macOS", FREE_DISK_MACOS))
)
"""What the images have and a build does not use: the Android SDK, other languages' tools, the other Xcodes and the
simulators. A Windows runner has the space."""


@dataclass(frozen=True)
class Runner:
    """Where a variant's job runs, and what sets its runner up before the plan's steps."""

    label: str
    setup: frozenset[Setup] = frozenset()


@dataclass(frozen=True)
class Triggers:
    """When the workflow runs: always on demand (``workflow_dispatch``); on a push to ``branches`` (only when one of
    ``paths`` changes, if any); on ``schedule`` (a cron line, UTC); on the tag of the release the recipe makes, if any,
    which it publishes (``release_tag``; ``False``: the release stays an artifact of the run)."""

    branches: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    schedule: str | None = None
    release_tag: bool = True

    def on(self, tags: Sequence[str] = ()) -> dict[str, object]:
        """``tags``: those the workflow publishes (``paths`` say nothing about them: GitHub's rule)."""
        found: dict[str, object] = {}
        push: dict[str, object] = {}
        if self.branches:
            push["branches"] = list(self.branches)
            if self.paths:
                push["paths"] = list(self.paths)
        if tags:
            push["tags"] = list(tags)
        if push:
            found["push"] = push
        if self.schedule is not None:
            found["schedule"] = [{"cron": self.schedule}]
        found["workflow_dispatch"] = {}
        return found


ON_DEMAND = Triggers()
"""Run on demand only (``workflow_dispatch``): a recipe that says nothing else."""


@dataclass(frozen=True)
class FromGit:
    """csorchestrator at ``ref`` (a tag, a branch) of its repository."""

    ref: str


@dataclass(frozen=True)
class FromTheProject:
    """The project is csorchestrator itself: its own source."""


InstallFrom = FromGit | FromTheProject
"""Where a workflow installs csorchestrator from, for the steps that are its own work."""


def requirement(chosen: InstallFrom | None, version: str) -> Result[str]:
    """What pip installs on a runner: the ``chosen`` csorchestrator; ``None``: the release ``version`` (the one that
    generates), by its tag (one not released has none: an error)."""
    match chosen:
        case FromTheProject():
            return Result.success(THE_PROJECT)
        case FromGit(ref):
            pass
        case None:
            found = _RELEASED.fullmatch(version)
            if found is None:
                message = f"the workflow runs csorchestrator, and {version} is not a release it can install"
                hint = 'name one in the recipe: p.recipe(csorchestrator=FromGit("<tag or branch>"))'
                return Result.failure([Diagnostic.error(GitHubWorkflowCode.NOT_RELEASED, message, hint=hint)])
            ref = f"v{found['release']}" + (f"-rc{found['rc']}" if found["rc"] else "")
    return Result.success(f"csorchestrator @ git+{CSORCHESTRATOR_GIT}@{ref}")


def runs_csorchestrator(fragments: Sequence[Fragment]) -> bool:
    return any(RunnerNeed.CSORCHESTRATOR in f.needs for f in fragments)


def runner_for(platform: Platform) -> Runner | None:
    """The GitHub-hosted runner of ``platform``; ``None``: GitHub has none."""
    match platform.host:
        case Host.LINUX:
            label = "ubuntu-" + platform.os_version.value.removeprefix("ubuntu")
            return Runner(f"{label}-arm" if platform.architecture is Architecture.ARM64 else label)
        case Host.MACOS if platform.architecture is Architecture.ARM64:  # macos-<n>: Apple Silicon images
            return Runner("macos-" + platform.os_version.value.removeprefix("macos"))
        case Host.WINDOWS if platform.architecture is Architecture.X64 and platform.os_version is OsVersion.WINDOWS_10:
            if platform.generator in VISUAL_STUDIO_RUNNERS:
                return Runner(VISUAL_STUDIO_RUNNERS[platform.generator])
            if platform.generator in NINJA_GENERATORS and platform.compiler_version in MSVC_RUNNERS:
                return Runner(MSVC_RUNNERS[platform.compiler_version], frozenset({Setup.MSVC}))
    return None


@dataclass(frozen=True)
class _Planned:
    variant: Variant
    runner: Runner
    steps: tuple[object, ...]  # the plan's, the variant's id as the matrix's
    fields: Mapping[str, str]  # its fragments' matrix fields

    @property
    def conditions(self) -> dict[str, bool]:
        """What an ``if`` can ask of its matrix entry, by field."""
        return {MULTI_CONFIG: _multi_config(self.variant), **{name: bool(v) for name, v in self.fields.items()}}


def assemble(
    name: str,
    fragments: Sequence[Fragment],
    triggers: Triggers = ON_DEMAND,
    installed: str = "",
    *,
    free_disk_space: bool = False,
) -> Result[dict[str, object]]:
    """The workflow of ``fragments`` (a GitHub run of a plan, in its order), named ``name``; ``installed``: the
    csorchestrator pip installs where a fragment needs it (``requirement``);
    ``free_disk_space``: in the variants' jobs, before anything else."""
    variants = list(dict.fromkeys(v for f in fragments if (v := _variant(f.step)) is not None))
    building = [f for f in fragments if f.job is JobKind.BUILD]
    releasing = [f for f in fragments if f.job is JobKind.RELEASE]
    publishing = [f for f in fragments if f.job is JobKind.PUBLISH and triggers.release_tag]
    tags = list(dict.fromkeys(f.tag for f in publishing if f.tag is not None))
    common = [f for f in building if _variant(f.step) is None]
    problems: list[Diagnostic] = []
    planned: list[_Planned] = []
    for variant in sorted(variants, key=_host_order):
        runner = _runner(variant, problems)
        if runner is None:
            continue
        own = [f for f in building if _variant(f.step) == variant]
        steps = tuple(_as_matrix(s, variant.name) for s in _job_steps((*common, *own), installed))
        fields = {name: value for f in own for name, value in f.matrix.items()}
        planned.append(_Planned(variant, runner, steps, fields))
    if problems:
        return Result.failure(problems)
    jobs: dict[str, object] = {}
    if not variants:
        jobs[COMMON_JOB] = {"runs-on": COMMON_RUNNER, "steps": _job_steps(common, installed)}
    if planned:
        jobs[JOB] = _matrix_job(planned, FREE_DISK_STEPS if free_disk_space else ())
    if releasing:
        jobs[RELEASE_JOB] = {
            "name": "Assemble release",
            "needs": list(jobs),
            "runs-on": COMMON_RUNNER,
            "steps": _job_steps(releasing, installed),
        }
    if publishing:
        jobs[PUBLISH_JOB] = {
            "name": "Publish GitHub release",
            "needs": list(jobs),
            "if": " || ".join(f"github.ref == 'refs/tags/{tag}'" for tag in tags),
            "runs-on": COMMON_RUNNER,
            "permissions": {"contents": "write"},
            "steps": _job_steps(publishing, installed),
        }
    return Result.success(
        {"name": name, "on": triggers.on(tags), "permissions": {"contents": "read"}, "jobs": jobs},
    )


def _job_steps(fragments: Sequence[Fragment], installed: str) -> list[WorkflowStep]:
    """The steps of ``fragments`` with what they need on the runner: the project checked out first (the action
    empties the folder; only for a step of its own source, or to install csorchestrator from it), csorchestrator
    installed before the first step that runs it."""
    steps: list[WorkflowStep] = []
    needed = {need for f in fragments for need in f.needs}
    if RunnerNeed.PROJECT in needed or (RunnerNeed.CSORCHESTRATOR in needed and installed == THE_PROJECT):
        steps.append({"name": "Checkout the project", "uses": ACTIONS_CHECKOUT})
    ready = False
    for fragment in fragments:
        if RunnerNeed.CSORCHESTRATOR in fragment.needs and not ready:
            install = shlex.join(["python", "-m", "pip", "install", installed])
            steps.append({"name": "Set up Python", "uses": SETUP_PYTHON, "with": {"python-version": PYTHON}})
            which = "the project's" if installed == THE_PROJECT else installed.rpartition("@")[2]
            steps.append({"name": f"Install csorchestrator ({which})", "shell": "bash", "run": install})
            ready = True
        steps += fragment.workflow_steps
    return steps


def _matrix_job(planned: Sequence[_Planned], first: Sequence[WorkflowStep] = ()) -> dict[str, object]:
    """One job, a matrix entry per variant. The variants with the same steps are a group; the groups' steps merged
    in one list (aligned: the steps they share once, in their order), a step not in every group run only on its
    group's entries (``if``): a multi-config generator's ``configure`` and a single-config one's ``configure debug``
    side by side, the build, install and test steps shared."""
    groups: dict[str, list[_Planned]] = {}
    for one in planned:
        groups.setdefault(json.dumps(one.steps), []).append(one)
    merged = _merge([group[0].steps for group in groups.values()])
    members = list(groups.values())
    conditions = [_condition([one for index in sorted(on) for one in members[index]], planned) for _, on in merged]
    uses_generator = any(c is not None and MULTI_CONFIG in c for c in conditions)
    setups = sorted({s for one in planned for s in one.runner.setup})
    entries = [
        {
            VARIANT: one.variant.name,
            RUNNER: one.runner.label,
            **({MULTI_CONFIG: _multi_config(one.variant)} if uses_generator else {}),
            **{setup.value: setup in one.runner.setup for setup in setups},
            **one.fields,
        }
        for one in planned
    ]
    setup_steps = [_only_if(SETUP_STEPS[s], f"${{{{ matrix.{s.value} }}}}") for s in setups]
    steps = [
        step if condition is None else _only_if(step, condition)  # type: ignore[arg-type]
        for (step, _), condition in zip(merged, conditions, strict=True)
    ]
    return {
        "name": MATRIX_VARIANT,
        "runs-on": MATRIX_RUNNER,
        "strategy": {"fail-fast": False, "matrix": {"include": entries}},
        "steps": [*first, *setup_steps, *steps],
    }


def _merge(lists: Sequence[Sequence[object]]) -> list[tuple[object, frozenset[int]]]:
    """The step lists as one: each step with the lists (their index) that have it. Aligned on the steps they share
    (difflib's matching, deterministic): where they differ, the first's steps, then the other's."""
    merged: list[tuple[object, frozenset[int]]] = [(step, frozenset({0})) for step in lists[0]] if lists else []
    for index, steps in enumerate(lists[1:], start=1):
        keys = [json.dumps(step) for step, _ in merged]
        theirs = [json.dumps(step) for step in steps]
        matcher = difflib.SequenceMatcher(a=keys, b=theirs, autojunk=False)
        aligned: list[tuple[object, frozenset[int]]] = []
        for tag, a0, a1, b0, b1 in matcher.get_opcodes():
            if tag == "equal":
                aligned += [(step, on | {index}) for step, on in merged[a0:a1]]
                continue
            aligned += merged[a0:a1]
            aligned += [(step, frozenset({index})) for step in steps[b0:b1]]
        merged = aligned
    return merged


def _multi_config(variant: Variant) -> bool:
    return variant.platform is not None and variant.platform.generator.multi_config


def _condition(on: Sequence[_Planned], planned: Sequence[_Planned]) -> str | None:
    """When a merged step runs: ``None`` in every variant; the field of the matrix that says its variants exactly, set
    or not (the generator's kind for configure, a fragment's own); else the variants by name. An entry without a
    field: not set."""
    names = [one.variant.name for one in on]
    if len(names) == len(planned):
        return None
    for name in dict.fromkeys(name for one in planned for name in one.conditions):
        having = {one.variant.name for one in planned if one.conditions.get(name, False)}
        if having == set(names):
            return f"${{{{ matrix.{name} }}}}"
        if having and having.isdisjoint(names) and len(having) + len(names) == len(planned):
            return f"${{{{ !matrix.{name} }}}}"
    return f"${{{{ contains(fromJSON('{json.dumps(names)}'), matrix.{VARIANT}) }}}}"


def _only_if(step: WorkflowStep, condition: str) -> dict[str, object]:
    """``step`` with its ``if``, after its name; one it has of its own holds too."""
    own = step.get("if")
    if isinstance(own, str):
        both = (c.removeprefix("${{").removesuffix("}}").strip() for c in (condition, own))
        condition = "${{ " + " && ".join(both) + " }}"
    name = {"name": step["name"]} if "name" in step else {}
    return {**name, "if": condition, **{k: v for k, v in step.items() if k not in ("name", "if")}}


def _runner(variant: Variant, problems: list[Diagnostic]) -> Runner | None:
    if variant.platform is None:
        problems.append(
            Diagnostic.error(
                GitHubWorkflowCode.NO_PLATFORM, f"variant {variant.name}: no platform, no runner can be chosen"
            )
        )
        return None
    runner = runner_for(variant.platform)
    if runner is None:
        problems.append(
            Diagnostic.error(
                GitHubWorkflowCode.NO_RUNNER,
                f"variant {variant.name}: GitHub has no hosted runner for it",
                hint="build it on a machine of that platform (csorchestrator run)",
            )
        )
    return runner


def _as_matrix(value: object, variant: str) -> object:
    """``value`` with the variant's id written as the matrix's (in every string: preset names, folders), but in an
    ``env``: data there names the variants (what each takes of the providers)."""
    if isinstance(value, str):
        return value.replace(variant, MATRIX_VARIANT)
    if isinstance(value, Mapping):
        return {k: v if k == "env" else _as_matrix(v, variant) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_as_matrix(v, variant) for v in value]
    return value


def _variant(key: StepKey) -> Variant | None:
    return key.scope.variant if isinstance(key.scope, PerVariant) else None


def _host_order(variant: Variant) -> int:
    return HOST_ORDER.index(variant.platform.host) if variant.platform is not None else len(HOST_ORDER)
