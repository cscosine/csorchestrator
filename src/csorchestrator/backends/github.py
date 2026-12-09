"""The GitHub backend: each handler adds the workflow steps of its step to the run, as fragments; S7 assembles them
into the workflow (jobs, matrix, release). Nothing runs here: a handler describes what GitHub will run."""

from collections.abc import Mapping
from dataclasses import dataclass

from csorchestrator.backends.backend import Backend, BackendRun, Handlers, RunInfo, StepContext
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.step import Action, Step

WorkflowStep = Mapping[str, object]
"""One step of a GitHub Actions job, in the structure of its YAML (``uses``, ``with``, ``run``, ``name``...)."""


@dataclass(frozen=True, kw_only=True)
class Fragment:
    """The workflow steps one action of one step adds, in order."""

    step: StepKey
    action: str
    workflow_steps: tuple[WorkflowStep, ...]


class GitHubRun(BackendRun["GitHubContext"]):
    """The fragments of the run, in the order of the plan."""

    def __init__(self, info: RunInfo) -> None:
        self.info = info
        self.fragments: list[Fragment] = []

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

    def add(self, *workflow_steps: WorkflowStep) -> None:
        """Add workflow steps for this action of this step."""
        self.run_state.fragments.append(
            Fragment(step=self.step.key, action=self.action.name, workflow_steps=tuple(workflow_steps))
        )


class GitHubBackend(Backend[GitHubContext]):
    def __init__(self, name: str = "github", handlers: Handlers[GitHubContext] | None = None) -> None:
        super().__init__(name, handlers)

    def begin(self, info: RunInfo) -> GitHubRun:
        return GitHubRun(info)
