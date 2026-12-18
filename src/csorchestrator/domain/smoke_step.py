"""The step of a smoke test in one variant (``smoke/<deployment>``, ``smoke/<deployment>/<name>``), of the archives its
deployment step made. On a developer's machine only when asked (the profile ``smoke``); in a generated workflow
always."""

import shlex
from dataclasses import dataclass
from enum import StrEnum

from csorchestrator.domain.package import Deployment
from csorchestrator.domain.packaging import DEPLOYMENT_PREFIX
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.smoke import SmokeTest
from csorchestrator.domain.step import Step

SMOKE_PREFIX = "smoke/"
SMOKE_GROUP = "smoke"


class SmokeSetting(StrEnum):
    """The values of a smoke step, by name (its run record)."""

    COMMAND = "command"
    MACHINES = "machines"


ON_BOTH, HERE_ONLY = "this one, then a clean one", "this one"
"""The machines a smoke test runs on."""


def smoke_id(deployment: str, test: SmokeTest) -> str:
    return SMOKE_PREFIX + deployment + (f"/{test.name}" if test.name is not None else "")


@dataclass(frozen=True, kw_only=True)
class SmokeStep(Step):
    """``command``: the test's on the system of this variant."""

    group: str | None = SMOKE_GROUP
    deployment: Deployment
    test: SmokeTest
    command: tuple[str, ...]

    on_request = True
    in_graph = False

    def __post_init__(self) -> None:
        made = DEPLOYMENT_PREFIX + self.deployment.name
        if made not in self.needs:
            object.__setattr__(self, "needs", (made, *self.needs))

    @property
    def variant(self) -> Variant | None:
        return self.scope.variant if isinstance(self.scope, PerVariant) else None

    def settings(self) -> tuple[tuple[str, str], ...]:
        machines = ON_BOTH if self.test.clean else HERE_ONLY
        return ((SmokeSetting.COMMAND, shlex.join(self.command)), (SmokeSetting.MACHINES, machines))
