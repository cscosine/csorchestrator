"""A whole GitHub workflow from the GitHub backend's fragments (plan S2g-2). Each variant's steps are the setup its
runner needs, the fragments of the steps common to every variant (the checkouts: a runner starts empty), then its
own, in the order of the plan, with its id as ``${{ matrix.variant }}``. One job runs them all, a matrix entry per
variant (its id, its runner, its setups; Linux first, then macOS, Windows), so the workflow grows with the steps of
a variant, not with the number of variants. Variants whose steps differ (a single- and a multi-config generator
configure differently) share the steps they have in common; a step not every variant has runs under an ``if`` (the
generator's kind, ``matrix.multi_config``, or the variants by name). Native steps only (B5): nothing of
csorchestrator runs on the runner.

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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from csorchestrator.backends.github import Fragment, WorkflowStep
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


class Setup(StrEnum):
    """What a runner may need before the plan's steps: a matrix field each (true where it is needed)."""

    MSVC = "msvc"


SETUP_STEPS: Mapping[Setup, WorkflowStep] = {
    Setup.MSVC: {"name": "Visual Studio developer environment", "uses": SETUP_MSVC, "with": {"arch": "x64"}},
}


@dataclass(frozen=True)
class Runner:
    """Where a variant's job runs, and what sets its runner up before the plan's steps."""

    label: str
    setup: frozenset[Setup] = frozenset()


@dataclass(frozen=True)
class Triggers:
    """When the workflow runs: always on demand (``workflow_dispatch``); on a push to ``branches`` (only when one of
    ``paths`` changes, if any); on ``schedule`` (a cron line, UTC)."""

    branches: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    schedule: str | None = None

    def on(self) -> dict[str, object]:
        found: dict[str, object] = {}
        if self.branches:
            push: dict[str, object] = {"branches": list(self.branches)}
            if self.paths:
                push["paths"] = list(self.paths)
            found["push"] = push
        if self.schedule is not None:
            found["schedule"] = [{"cron": self.schedule}]
        found["workflow_dispatch"] = {}
        return found


ON_DEMAND = Triggers()
"""Run on demand only (``workflow_dispatch``): a recipe that says nothing else."""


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


def assemble(name: str, fragments: Sequence[Fragment], triggers: Triggers = ON_DEMAND) -> Result[dict[str, object]]:
    """The workflow of ``fragments`` (a GitHub run of a plan, in its order), named ``name``."""
    variants = list(dict.fromkeys(v for f in fragments if (v := _variant(f.step)) is not None))
    common = [s for f in fragments if _variant(f.step) is None for s in f.workflow_steps]
    problems: list[Diagnostic] = []
    planned: list[_Planned] = []
    for variant in sorted(variants, key=_host_order):
        runner = _runner(variant, problems)
        if runner is None:
            continue
        own = [s for f in fragments if _variant(f.step) == variant for s in f.workflow_steps]
        steps = tuple(_as_matrix(s, variant.name) for s in (*common, *own))
        planned.append(_Planned(variant, runner, steps))
    if problems:
        return Result.failure(problems)
    jobs: dict[str, object] = {}
    if not variants:
        jobs[COMMON_JOB] = {"runs-on": COMMON_RUNNER, "steps": common}
    if planned:
        jobs[JOB] = _matrix_job(planned)
    return Result.success(
        {"name": name, "on": triggers.on(), "permissions": {"contents": "read"}, "jobs": jobs},
    )


def _matrix_job(planned: Sequence[_Planned]) -> dict[str, object]:
    """One job, a matrix entry per variant. The variants with the same steps are a group; the groups' steps merged
    in one list (aligned: the steps they share once, in their order), a step not in every group run only on its
    group's entries (``if``): a multi-config generator's ``configure`` and a single-config one's ``configure debug``
    side by side, the build, install and test steps shared."""
    groups: dict[str, list[_Planned]] = {}
    for one in planned:
        groups.setdefault(json.dumps(one.steps), []).append(one)
    merged = _merge([group[0].steps for group in groups.values()])
    members = list(groups.values())
    by_generator = _by_generator(members)
    conditions = [_condition(on, members, by_generator) for _, on in merged]
    uses_generator = any(c is not None and MULTI_CONFIG in c for c in conditions)
    setups = sorted({s for one in planned for s in one.runner.setup})
    entries = [
        {
            VARIANT: one.variant.name,
            RUNNER: one.runner.label,
            **({MULTI_CONFIG: _multi_config(one.variant)} if uses_generator else {}),
            **{setup.value: setup in one.runner.setup for setup in setups},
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
        "steps": [*setup_steps, *steps],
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


def _by_generator(members: Sequence[Sequence[_Planned]]) -> dict[bool, frozenset[int]]:
    """The groups whose variants are all multi-config (``True``) or all single-config (``False``)."""
    found: dict[bool, set[int]] = {True: set(), False: set()}
    for index, group in enumerate(members):
        kinds = {_multi_config(one.variant) for one in group}
        if len(kinds) == 1:
            found[kinds.pop()].add(index)
    return {kind: frozenset(groups) for kind, groups in found.items()}


def _condition(
    on: frozenset[int], members: Sequence[Sequence[_Planned]], by_generator: Mapping[bool, frozenset[int]]
) -> str | None:
    """When a merged step runs: ``None`` in every group; the generator's kind when it says the groups exactly (the
    common case: configure); else the variants by name."""
    if len(on) == len(members):
        return None
    for multi, groups in by_generator.items():
        mixed = len(groups) + len(by_generator[not multi]) < len(members)
        if on == groups and not mixed:
            return f"${{{{ {'' if multi else '!'}matrix.{MULTI_CONFIG} }}}}"
    names = [one.variant.name for index in sorted(on) for one in members[index]]
    return f"${{{{ contains(fromJSON('{json.dumps(names)}'), matrix.{VARIANT}) }}}}"


def _only_if(step: WorkflowStep, condition: str) -> dict[str, object]:
    """``step`` with its ``if``, after its name."""
    name = {"name": step["name"]} if "name" in step else {}
    return {**name, "if": condition, **{k: v for k, v in step.items() if k != "name"}}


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
    """``value`` with the variant's id written as the matrix's (in every string: preset names, folders)."""
    if isinstance(value, str):
        return value.replace(variant, MATRIX_VARIANT)
    if isinstance(value, Mapping):
        return {k: _as_matrix(v, variant) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_as_matrix(v, variant) for v in value]
    return value


def _variant(key: StepKey) -> Variant | None:
    return key.scope.variant if isinstance(key.scope, PerVariant) else None


def _host_order(variant: Variant) -> int:
    return HOST_ORDER.index(variant.platform.host) if variant.platform is not None else len(HOST_ORDER)
