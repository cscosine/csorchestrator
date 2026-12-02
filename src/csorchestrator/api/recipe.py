"""The recipe: what a project script gives csorchestrator. In S0 its steps and the backend with their handlers; the
project API (S6) builds it from repositories, providers and builders."""

from dataclasses import dataclass

from csorchestrator.backends.local import LocalBackend
from csorchestrator.domain.plan import PlanRule
from csorchestrator.domain.profile import Profile
from csorchestrator.domain.step import Step


@dataclass(frozen=True, kw_only=True)
class Recipe:
    name: str
    steps: tuple[Step, ...]
    backend: LocalBackend
    profiles: tuple[Profile, ...] = ()
    """The project's own profiles (committed), beside csorchestrator's and the developer's."""
    rules: tuple[PlanRule, ...] = ()
