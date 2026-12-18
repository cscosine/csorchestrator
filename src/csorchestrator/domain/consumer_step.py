"""The step of a consumer in one variant (``consumer/<name>``): a folder taken as a CMake project of its own, built as a
user of the project's packages builds it: copied out of its repository, its workspace filled with what it names only, on
a clean machine. Its deployments are archived in ``consumers/<variant>/<name>`` for their smoke tests
(``domain.smoke_step``); nothing of it is released. On a developer's machine only when asked (the profile ``smoke``); in
a generated workflow always."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.claims import Claim, Folder
from csorchestrator.domain.cscmake_build import CsCMakeBuild
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.plan import resolve_need
from csorchestrator.domain.provide_step import TakesProviders
from csorchestrator.domain.smoke_step import consumer_folder
from csorchestrator.domain.step import Step
from csorchestrator.domain.system import Needed, not_on_a_clean_machine

CONSUMER_PREFIX = "consumer/"
CONSUMER_GROUP = "consumer"


class ConsumerStepCode(StrEnum):
    VARIANT = "consumer.variant"
    SOFTWARE = "consumer.software"
    CHECKOUT = "consumer.checkout"
    PACKAGE = "consumer.package-missing"
    LAYOUT = "consumer.layout"


class ConsumerSetting(StrEnum):
    """The values of a consumer step, by name (its run record)."""

    SOURCE = "source"
    PACKAGES = "packages"
    PROVIDERS = "providers"
    SYSTEM = "system"
    FOLDER = "folder"


@dataclass(frozen=True)
class FolderOf:
    """A folder of a repository, by its checkout's step id, or of the project (``None``)."""

    checkout: str | None
    path: PurePosixPath

    def describe(self) -> str:
        return f"{self.path} of " + (self.checkout if self.checkout is not None else "the project")


@dataclass(frozen=True, kw_only=True)
class ConsumerStep(TakesProviders):
    """``source``, built by ``build`` (as a project of its own: its folders are in the copy's workspace) with the
    ``checkouts`` (step ids) in its ``src/`` and, in its ``libs/``, the ``packages`` of this project (a repository, the
    id of its build) and the providers' ones of ``requests``. ``needed``: of the system, its own and its packages';
    ``deployments``: those it makes and a test starts."""

    group: str | None = CONSUMER_GROUP
    project: str
    version: str
    name: str
    source: FolderOf
    build: CsCMakeBuild
    checkouts: tuple[str, ...]
    packages: tuple[tuple[str, str], ...] = ()
    needed: Needed = Needed()
    deployments: tuple[str, ...] = ()

    on_request = True
    in_graph = False

    def __post_init__(self) -> None:
        own = (self.source.checkout,) if self.source.checkout is not None else ()
        needs = (*own, *self.checkouts, *(build for _, build in self.packages), *self.needs)
        object.__setattr__(self, "needs", tuple(dict.fromkeys(needs)))

    @property
    def out(self) -> PurePosixPath | None:
        return None if self.variant is None else consumer_folder(self.variant, self.name)

    def validate(self) -> tuple[Diagnostic, ...]:
        if self.variant is None or self.build.platform is None:
            message = f"{self.key.describe()!r} is not in a build variant"
            return (Diagnostic.error(ConsumerStepCode.VARIANT, message, step=self.key),)
        if self.needed.software:
            message = not_on_a_clean_machine(self.name, self.needed)
            return (Diagnostic.error(ConsumerStepCode.SOFTWARE, message, step=self.key),)
        return ()

    def validate_against(self, steps: Sequence[Step]) -> tuple[Diagnostic, ...]:
        """What it copies: checkouts of the recipe."""
        keys = {s.key: s for s in steps}
        wanted = dict.fromkeys((*((self.source.checkout,) if self.source.checkout else ()), *self.checkouts))
        found = {name: resolve_need(name, self.scope, keys) for name in wanted}
        return tuple(
            Diagnostic.error(ConsumerStepCode.CHECKOUT, f"{self.name}: {name!r} is not a checkout", step=self.key)
            for name, key in found.items()
            if key is None or not isinstance(keys[key], Checkout)
        )

    def claims(self) -> tuple[Claim, ...]:
        return () if self.out is None else (Claim(Folder(self.out), f"the consumer {self.name}"),)

    def settings(self) -> tuple[tuple[str, str], ...]:
        return (
            (ConsumerSetting.SOURCE, self.source.describe()),
            (ConsumerSetting.PACKAGES, ", ".join(repo for repo, _ in self.packages)),
            (ConsumerSetting.PROVIDERS, ", ".join(r.describe() for r in self.requests if r.packages)),
            (ConsumerSetting.SYSTEM, ", ".join(p.name for p in self.needed.apt)),
            (ConsumerSetting.FOLDER, str(self.out)),
        )
