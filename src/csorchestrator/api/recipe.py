"""The recipe: what a project script gives csorchestrator. Its steps, its profiles, and the extensions handling its
own step kinds; the project API (``api.project``) builds it from repositories and their relations."""

from dataclasses import dataclass

from csorchestrator.api.extension import Extension
from csorchestrator.backends.github_retry import RETRIED, Retry
from csorchestrator.backends.github_workflow import ON_DEMAND, InstallFrom, Triggers
from csorchestrator.domain.package import Published
from csorchestrator.domain.plan import PlanRule
from csorchestrator.domain.profile import Profile
from csorchestrator.domain.step import Step


@dataclass(frozen=True, kw_only=True)
class Recipe:
    name: str
    steps: tuple[Step, ...]
    extensions: tuple[Extension, ...] = ()
    """The handlers of the project's own step kinds, per backend (csorchestrator's own kinds need none)."""
    profiles: tuple[Profile, ...] = ()
    """The project's own profiles (committed), beside csorchestrator's and the developer's."""
    rules: tuple[PlanRule, ...] = ()
    triggers: Triggers = ON_DEMAND
    """When its generated GitHub workflow runs (``generate github``): on demand only by default."""
    retry: Retry | None = RETRIED
    """The workflow written beside the generated one, which runs again the jobs GitHub had no runner for; ``None``: no
    such workflow."""
    csorchestrator: InstallFrom | None = None
    """The csorchestrator its generated workflow installs, for the steps it runs there (the release's): ``None``: the
    released one that generates it."""
    free_disk_space: bool = False
    """Its generated workflow first deletes what a runner's image has and a build does not use (Linux, macOS)."""
    published: tuple[Published, ...] = ()
    """The repositories the project releases (``Repo.publish``): the release store's (S6)."""
