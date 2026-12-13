"""The step of a repository's quality checks in one variant (``quality/<name>``), after its build. On a developer's
machine only when asked (the profile ``quality``), in every variant that can; in a generated workflow always, in one."""

from dataclasses import dataclass
from enum import StrEnum

from csorchestrator.domain.quality import Check
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Step

QUALITY_PREFIX = "quality/"


class QualitySetting(StrEnum):
    """The values of a quality step, by name (its run record)."""

    CHECKS = "checks"


@dataclass(frozen=True, kw_only=True)
class QualityStep(Step):
    """``checks``: those asked, each one must run; ``build``: the id of the build checked, in the same variant;
    ``in_workflow``: its variant is the one a generated workflow checks."""

    repo: str
    build: str
    checks: tuple[Check, ...]
    in_workflow: bool = False

    on_request = True
    in_graph = False

    @property
    def variant(self) -> Variant | None:
        return self.scope.variant if isinstance(self.scope, PerVariant) else None

    def settings(self) -> tuple[tuple[str, str], ...]:
        return ((QualitySetting.CHECKS, ", ".join(c.value for c in self.checks)),)
