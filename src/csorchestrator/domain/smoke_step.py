"""The step of a smoke test in one variant (``smoke/<deployment>``, ``smoke/<deployment>/<name>``), of the archives its
deployment step made, or the one of the consumer it is a deployment of. On a developer's machine only when asked (the
profile ``smoke``); in a generated workflow always."""

import shlex
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from csorchestrator.domain.package import Deployment
from csorchestrator.domain.packaging import DEPLOYMENT_PREFIX, deployment_folder
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.smoke import SmokeTest
from csorchestrator.domain.step import Step
from csorchestrator.domain.workspace import Area

SMOKE_PREFIX = "smoke/"
SMOKE_GROUP = "smoke"


class SmokeSetting(StrEnum):
    """The values of a smoke step, by name (its run record)."""

    COMMAND = "command"
    MACHINES = "machines"


ON_BOTH, HERE_ONLY, CLEAN_ONLY = "this one, then a clean one", "this one", "a clean one"
"""The machines a smoke test runs on."""


def consumer_folder(variant: Variant, consumer: str) -> PurePosixPath:
    """What a consumer's build made, the archives of each of its deployments: ``consumers/<variant>/<consumer>``."""
    return Area.CONSUMERS.folder / variant.name / consumer


def smoke_id(deployment: str, test: SmokeTest) -> str:
    return SMOKE_PREFIX + deployment + (f"/{test.name}" if test.name is not None else "")


@dataclass(frozen=True, kw_only=True)
class SmokeStep(Step):
    """``command``: the test's on the system of this variant. ``consumer``: the id of the step of the consumer whose
    deployment it is (built on a clean machine already, so tried on another one only); ``None``: a repository's."""

    group: str | None = SMOKE_GROUP
    project: str
    deployment: Deployment
    consumer: str | None = None
    test: SmokeTest
    command: tuple[str, ...]

    on_request = True
    in_graph = False

    def __post_init__(self) -> None:
        made = self.consumer or DEPLOYMENT_PREFIX + self.name
        if made not in self.needs:
            object.__setattr__(self, "needs", (made, *self.needs))

    @property
    def name(self) -> str:
        """The deployment's, in the project."""
        return self.deployment.named_in(self.project)

    @property
    def archives(self) -> PurePosixPath:
        assert self.variant is not None  # the project API made it in one
        if self.consumer is None:
            return deployment_folder(self.variant, self.name)
        return consumer_folder(self.variant, self.deployment.repo) / self.deployment.name

    @property
    def here(self) -> bool:
        """On the machine that built it too."""
        return self.consumer is None or not self.test.clean

    @property
    def variant(self) -> Variant | None:
        return self.scope.variant if isinstance(self.scope, PerVariant) else None

    def settings(self) -> tuple[tuple[str, str], ...]:
        machines = HERE_ONLY if not self.test.clean else ON_BOTH if self.here else CLEAN_ONLY
        return ((SmokeSetting.COMMAND, shlex.join(self.command)), (SmokeSetting.MACHINES, machines))
