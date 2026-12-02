"""The identity of a step: its id and its scope, as fields. The same id in two variants is two steps; an id is never
parsed for anything else."""

from dataclasses import dataclass

from csorchestrator.domain.scope import COMMON, Scope


@dataclass(frozen=True)
class StepKey:
    id: str
    scope: Scope = COMMON

    def describe(self) -> str:
        return self.scope.describe_step(self.id)
