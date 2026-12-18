"""The GitHub backend: each handler adds the workflow steps of its step to the run, as fragments;
``backends.github_workflow`` assembles them into the workflow (jobs, matrix, release). Nothing runs here: a handler
describes what GitHub will run.

A runner has the folders of a project on a developer's machine: the project's repository in the job's working folder,
the workspace in its ``_csw``. A handler whose step is csorchestrator's own work (a package, a record, a release)
says that its fragment needs csorchestrator there (``RunnerNeed``)."""

import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePosixPath
from typing import Any

from csorchestrator.backends.backend import Backend, BackendRun, Handlers, RunInfo, StepContext
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.step import Action, Step
from csorchestrator.domain.workspace import STANDALONE_WORKSPACE

WorkflowStep = Mapping[str, object]
"""One step of a GitHub Actions job, in the structure of its YAML (``uses``, ``with``, ``run``, ``name``...)."""

WORKSPACE = PurePosixPath(STANDALONE_WORKSPACE)
"""The workspace on a runner, from the job's working folder (the project's repository)."""


def on_runner(folder: PurePosixPath) -> str:
    """A folder of the workspace, from the job's working folder."""
    return str(WORKSPACE / folder)


def matrix_field(name: str) -> str:
    """The value of a field of the variant's matrix entry, in a workflow step."""
    return f"${{{{ matrix.{name} }}}}"


def readable(data: dict[str, Any]) -> str:
    """JSON, an entry of each table on a line of its own."""
    parts = []
    for key, value in data.items():
        if isinstance(value, dict) and value:
            lines = [f"    {json.dumps(k)}: {json.dumps(v)}" for k, v in value.items()]
            parts.append(f"  {json.dumps(key)}: {{\n" + ",\n".join(lines) + "\n  }")
        else:
            parts.append(f"  {json.dumps(key)}: {json.dumps(value)}")
    return "{\n" + ",\n".join(parts) + "\n}\n"


TAG_JOB = "tag"
"""The first job of a workflow that publishes: what the run is for."""
TAG_VERSION = "version"
"""Its output: the version the tag of the run says."""
THE_TAGS_VERSION = f"${{{{ needs.{TAG_JOB}.outputs.{TAG_VERSION} }}}}"
"""In a step of a run of a tag: its version, checked (the recipe's, or a candidate of it)."""


class RunnerNeed(Enum):
    """What a fragment needs on the runner before its steps, beside the plan's own steps."""

    PROJECT = "project"
    """The project's repository, checked out in the job's working folder."""
    CSORCHESTRATOR = "csorchestrator"
    """``csorchestrator-ci`` installed."""


class JobKind(Enum):
    """The job a fragment is in."""

    BUILD = "build"
    """A variant's (a common step: every variant's)."""
    RELEASE = "release"
    """The one after every variant's."""
    PUBLISH = "publish"
    """The one after the release's, only in a run of a candidate's tag; it can write."""
    PROMOTE = "promote"
    """The only one of a run of the final release's tag (``Fragment.tag``); it can write."""


@dataclass(frozen=True, kw_only=True)
class Fragment:
    """The workflow steps one action of one step adds, in order."""

    step: StepKey
    action: str
    workflow_steps: tuple[WorkflowStep, ...]
    needs: frozenset[RunnerNeed] = frozenset()
    job: JobKind = JobKind.BUILD
    matrix: Mapping[str, str] = field(default_factory=dict)
    """Fields of the variant's matrix entry its steps read (``matrix_field``), not empty: the same steps in variants
    with other values are one step, and a step of only the variants with the field runs where it is set."""
    tag: str | None = None
    """Of a ``JobKind.PUBLISH`` or ``PROMOTE`` fragment: the tag of the final release; a tag pushed runs the
    workflow, and is this one or a candidate's of it (``<tag>-rc2``)."""


class GitHubRun(BackendRun["GitHubContext"]):
    """The fragments of the run, in the order of the plan."""

    def __init__(self, info: RunInfo) -> None:
        self.info = info
        self._added: list[Fragment] = []
        self._lock = threading.Lock()  # steps independent of each other run at the same time

    def add(self, fragment: Fragment) -> None:
        with self._lock:
            self._added.append(fragment)

    @property
    def fragments(self) -> list[Fragment]:
        """In the order of the plan whatever order the steps ran in (concurrent ones finish in any): the same plan,
        the same workflow. A step's own fragments in the order it added them."""
        order = {entry.step.key: i for i, entry in enumerate(self.info.plan.entries)}
        with self._lock:
            added = list(self._added)
        return sorted(added, key=lambda f: order.get(f.step, len(order)))

    def context(self, step: Step, action: Action, configurations: tuple[Configuration, ...] = ()) -> "GitHubContext":
        return GitHubContext(info=self.info, step=step, action=action, configurations=configurations, run_state=self)


class GitHubContext(StepContext):
    def __init__(
        self,
        *,
        info: RunInfo,
        step: Step,
        action: Action,
        configurations: tuple[Configuration, ...] = (),
        run_state: GitHubRun,
    ) -> None:
        super().__init__(info=info, step=step, action=action, configurations=configurations)
        self.run_state = run_state

    def add(
        self,
        *workflow_steps: WorkflowStep,
        needs: frozenset[RunnerNeed] = frozenset(),
        job: JobKind = JobKind.BUILD,
        matrix: Mapping[str, str] | None = None,
        tag: str | None = None,
    ) -> None:
        """Add workflow steps for this action of this step: what they ``need`` on the runner, the ``job`` they are
        in, the ``matrix`` fields they read, the ``tag`` of the release they publish."""
        self.run_state.add(
            Fragment(
                step=self.step.key,
                action=self.action.name,
                workflow_steps=tuple(workflow_steps),
                needs=needs,
                job=job,
                matrix=matrix or {},
                tag=tag,
            )
        )


class GitHubBackend(Backend[GitHubContext]):
    def __init__(self, name: str = "github", handlers: Handlers[GitHubContext] | None = None) -> None:
        super().__init__(name, handlers)

    def begin(self, info: RunInfo) -> GitHubRun:
        return GitHubRun(info)
