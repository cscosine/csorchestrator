"""The project API, its first part (plan B13): a recipe written as repositories and their relations, compiled to the
steps of the domain::

    p = Project("libs", variants=(linux_gcc, windows_vs), git="https://github.com/me")
    p.repo("csCMake", ref="v2.0.0")
    eigen = p.repo("eigen3", ref="v5.0.1").build(CsCMake(RELEASE)).publish(Package.HEADERS)
    fmt = p.repo("fmt", ref="v12.2.1").build(CsCMake(DEBUG, RELEASE)).publish()
    p.repo("fmt-eigen", ref="main").build(CsCMake(RELEASE)).depends_on(eigen, fmt).publish(Package.HEADERS)
    catch2 = p.repo("Catch2", ref="v3.16.1").build(CsCMake(DEBUG, RELEASE)).publish()
    p.repo("CLI11", ref="v2.7.2").build(CsCMake(RELEASE)).depends_on(catch2, use=Use.TEST).publish(Package.HEADERS)

    def create_recipe() -> Recipe:
        return p.recipe()

What it compiles to: a checkout per repository (its name, in ``<workspace>/src/<name>`` or the ``folder`` it names);
per variant, the build step of each built repository (``build/<name>``), made by the ``Builder`` it names
(``toolbox.cscmake.CsCMake``), needing the builds of what it depends on and the repositories in the folders its
builder requires (csCMake's: ``<workspace>/src/csCMake``; csCMake is a repository as any other, checked out, not
built);
a dependency for the tests only (``Use.TEST``), or only to build it (``Use.BUILD_ONLY``), is built first as well, and is
not one its consumers need;
in the order the repositories are declared. The project's own
source (``self_repo``) is built in place. The steps are tagged by kind (``ProjectTag``) for the profiles, and mix with
steps written by hand (``recipe(steps=...)``; ``Repo.checkout_id`` / ``build_id`` to name them as needs).

A mistake is a ``ProjectError`` when it is made (a repository declared twice, built twice, a dependency on another
project's repository) or when the project is compiled (a dependency on a repository not built, a cycle, a folder a
builder requires that no repository is in, something published by a project without a version). Publishing is
recorded (``Recipe.published``, with the repositories each is built against) and makes, per variant, the steps of the
variant's part of the release (``domain.packaging``), tagged ``release``: the package of each published repository
the variant makes (``package/<name>``, after its build), the archives of each deployment named (``Repo.deployment``,
``deployment/<name>``; its smoke tests, ``smoke/<name>``, on request), then the variant's part of the release manifest,
its record (``release-manifest``); then, common, the release made of every variant's part (``release``, in
``<workspace>/release/<project>-<version>``). A consumer (``Project.consumer``) is a step of each variant
(``consumer/<name>``), on request, with the smoke tests of its deployments.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Protocol

from csorchestrator.api.extension import Extension
from csorchestrator.api.recipe import Recipe
from csorchestrator.backends.github_retry import RETRIED, Retry
from csorchestrator.backends.github_workflow import ON_DEMAND, InstallFrom, Triggers
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.consumer_step import CONSUMER_PREFIX, ConsumerStep, FolderOf
from csorchestrator.domain.cscmake_build import BUILD_PREFIX, THE_PROJECT, BuildSource, FromCheckout
from csorchestrator.domain.package import Deployment, Package, Published, Use
from csorchestrator.domain.packaging import (
    DEPLOYMENT_PREFIX,
    PACKAGE_PREFIX,
    RECORD_ID,
    RELEASE_ID,
    DeploymentStep,
    PackageStep,
    RecordStep,
    ReleaseStep,
    SourceOf,
)
from csorchestrator.domain.plan import PlanRule
from csorchestrator.domain.platform import Difference, Host, avoid_order
from csorchestrator.domain.profile import Profile, Selection, TagTarget
from csorchestrator.domain.provide_step import PROVIDE_ID, ProvideStep
from csorchestrator.domain.providing import ProviderRequest
from csorchestrator.domain.quality import Check, can_check, workflow_variant
from csorchestrator.domain.quality_step import QUALITY_PREFIX, QualityStep
from csorchestrator.domain.release import expected_release, is_prerelease, system_of
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.smoke import TIMEOUT, AnyAssessor, Requires, SmokeTest, combined, flat, problem_of
from csorchestrator.domain.smoke_step import SmokeStep, smoke_id
from csorchestrator.domain.step import Step
from csorchestrator.domain.system import ANY, Needed, On, SystemNeed, SystemSoftware, is_apt_name, needed_by
from csorchestrator.domain.system_step import SYSTEM_ID, SystemStep
from csorchestrator.domain.workspace import CSCMAKE, Area
from csorchestrator.foundation.git import web_url
from csorchestrator.toolbox.cscmake import CsCMake


class ProjectTag(StrEnum):
    """The tags of the steps a project compiles to, by kind (a profile selects them: ``tag:checkout``)."""

    CHECKOUT = "checkout"
    PROVIDE = "provide"
    BUILD = "build"
    RELEASE = "release"
    QUALITY = "quality"
    SMOKE = "smoke"


class StandardProfile(StrEnum):
    """The names of the profiles ``standard_profiles`` gives."""

    CHECKOUT = "checkout"
    CHECKOUT_BUILD = "checkout-build"
    BUILD = "build"
    RELEASE = "release"
    QUALITY = "quality"
    SMOKE = "smoke"


def standard_profiles() -> tuple[Profile, ...]:
    """The profiles of every project, by the tags of its steps (``p.recipe()`` has them): the
    checkouts; the checkouts, the providers and the builds; the providers and the builds of the sources as they are;
    the release from what is installed; the quality checks of what is built (``all`` leaves them out on a developer's
    machine, not in a workflow). The recipe's ``all`` runs everything."""

    def tags(*chosen: ProjectTag) -> tuple[Selection, ...]:
        return tuple(Selection(target=TagTarget(t)) for t in chosen)

    return (
        Profile(
            name=StandardProfile.CHECKOUT.value, description="the checkouts only", selections=tags(ProjectTag.CHECKOUT)
        ),
        Profile(
            name=StandardProfile.CHECKOUT_BUILD.value,
            description="the checkouts, the providers and the builds, no release",
            selections=tags(ProjectTag.CHECKOUT, ProjectTag.PROVIDE, ProjectTag.BUILD),
        ),
        Profile(
            name=StandardProfile.BUILD.value,
            description="the providers and the builds, of the sources as they are",
            selections=tags(ProjectTag.PROVIDE, ProjectTag.BUILD),
        ),
        Profile(
            name=StandardProfile.RELEASE.value,
            description="the packages, each variant's part and the release, from what is installed",
            selections=tags(ProjectTag.RELEASE),
        ),
        Profile(
            name=StandardProfile.QUALITY.value,
            description="the quality checks, of what is built",
            selections=tags(ProjectTag.QUALITY),
        ),
        Profile(
            name=StandardProfile.SMOKE.value,
            description="the deployments' archives and the consumers, of what is installed, and their smoke tests",
            selections=tags(ProjectTag.SMOKE),
        ),
    )


_DEPLOYMENT_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
"""csCMake's rule (``cs_deployment``)."""
_CONSUMER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
NO_VERSION = "0.0.0"
"""In the names of the archives of a consumer, never released, of a project that has none."""


class ProjectError(ValueError):
    """A mistake in a project's description, found before any step runs."""


class Builder(Protocol):
    """How a repository is built (``Repo.build``): csCMake's (``toolbox.cscmake.CsCMake``) or the recipe's own
    commands (``toolbox.commands.Commands``)."""

    @property
    def name(self) -> str:
        """For the messages: ``csCMake``."""
        ...

    @property
    def requires(self) -> tuple[PurePosixPath, ...]:
        """The folders of the workspace its builds need (csCMake's: ``csCMake``): the repositories there are needs of
        each build."""
        ...

    @property
    def checks(self) -> tuple[Check, ...]:
        """The quality checks asked of its builds (csCMake's); ``()``: none."""
        ...

    def step(
        self, *, id: str, source: BuildSource, variant: Variant, needs: tuple[str, ...], tags: frozenset[str]
    ) -> Step:
        """The build of ``source`` in ``variant``."""
        ...


class DeploymentOf:
    """A deployment, released (``Repo.deployment``) or of a consumer (``Consumer.deployment``), and its smoke tests."""

    def __init__(self, deployment: Deployment) -> None:
        self.deployment = deployment
        self.tests: list[SmokeTest] = []

    def smoke(
        self,
        program: str,
        *arguments: str,
        name: str | None = None,
        requires: Requires = (),
        assessor: AnyAssessor | Sequence[AnyAssessor] = (),
        exit_code: int | None = 0,
        timeout: float = TIMEOUT,
        on: Mapping[Host, Sequence[str] | None] | None = None,
        clean_environment: bool = True,
        clean: bool = True,
    ) -> "DeploymentOf":
        """A smoke test: ``program`` of the deployment (``bin/app``, ``.exe`` added on Windows) started with
        ``arguments``, from its archive extracted elsewhere, in every variant and configuration it is made in. In the
        arguments, ``{folder}`` is the deployment, ``{files}`` the project's files it requires, ``{out}`` an empty
        folder, the one it is started in.

        It passes when it ends within ``timeout`` seconds with ``exit_code`` (``None``: any), and ``assessor``, one or
        several, finds nothing wrong. ``requires``: what it needs beside the deployment, one or several. Both:
        ``toolbox.smoke``. ``on``:
        another program and arguments on a system, or ``None``: not run there. ``clean_environment``: without the
        caller's variables. ``name``: needed from the second test on.

        Two runs: on the machine that built it, then, unless ``clean=False``, on a clean one, with only what the
        deployment says to install (Ubuntu and Windows: a container of the bare system, Docker needed; macOS: this
        machine, what was added to it out of reach). Failed on the second only, it needs something it does not say.
        A consumer's, built on a clean machine already: on another one only; with ``clean=False``, on this one.

        In a generated workflow always, before the release; on a developer's machine with ``run -p smoke``."""
        where = f"{self.deployment.repo}: smoke test of {self.deployment.name}"
        try:
            needs = combined(flat(requires))
        except ValueError as e:
            raise ProjectError(f"{where}: {e}") from None
        test = SmokeTest(
            command=(program, *arguments),
            name=name,
            on={host: None if said is None else tuple(said) for host, said in (on or {}).items()},
            exit_code=exit_code,
            timeout=timeout,
            clean_environment=clean_environment,
            clean=clean,
            needs=needs,
            assessors=tuple(assessor) if isinstance(assessor, Sequence) else (assessor,),
        )
        problem = problem_of(test)
        if problem is not None:
            raise ProjectError(f"{where}: {problem}")
        if any(t.name == name for t in self.tests):
            raise ProjectError(f"{where}: " + (f"{name!r} said twice" if name else "a second one needs a name (name=)"))
        self.tests.append(test)
        return self


@dataclass(frozen=True)
class Folder:
    """A folder of a repository (``Repo.folder``) or of the project (``Project.folder``), to take as a project of its
    own (``Project.consumer``)."""

    project: "Project"
    repo: "Repo | None"
    path: PurePosixPath


def _folder(project: "Project", repo: "Repo | None", path: str) -> Folder:
    found = PurePosixPath(path)
    if not found.parts or found.is_absolute() or ".." in found.parts or "\\" in path:
        whose = repo.name if repo is not None else project.name
        raise ProjectError(f"{whose}: folder {path!r}: relative to it, with /, without ..")
    return Folder(project, repo, found)


def _deployment(owner: str, name: str, others: "list[DeploymentOf]") -> DeploymentOf:
    """One more of ``owner``'s."""
    if _DEPLOYMENT_NAME.fullmatch(name) is None:
        raise ProjectError(f"{owner}: deployment {name!r}: a letter, then letters, digits and _ (csCMake's)")
    if any(d.deployment.name == name for d in others):
        raise ProjectError(f"{owner}: the deployment {name!r} said twice")
    others.append(DeploymentOf(Deployment(name, owner)))
    return others[-1]


def _apt_names(owner: str, apt: Sequence[str]) -> tuple[str, ...]:
    wrong = next((name for name in apt if not is_apt_name(name)), None)
    if wrong is not None:
        raise ProjectError(f"{owner}: system: {wrong!r} is not a name of an apt package")
    return tuple(dict.fromkeys(apt))


class Repo:
    """A repository of a project: checked out, built, depended on, published. Its methods return the repository, so
    they chain; each is said once."""

    def __init__(self, project: "Project", name: str, source: BuildSource, checkout: Checkout | None) -> None:
        self._project = project
        self.name = name
        self._source = source
        self._checkout = checkout
        self._builder: Builder | None = None
        self._depends_on: list[Repo] = []  # every one, in the order said
        self._uses: dict[int, Use] = {}  # by id of the repository depended on
        self._provided: dict[tuple[str, str], Use] = {}  # (provider, package): its use, in the order said
        self._system: list[tuple[SystemNeed, Use]] = []
        self._published: Package | None = None
        self._version: str | None = None
        self._deployments: list[DeploymentOf] = []

    @property
    def checkout_id(self) -> str | None:
        """Its checkout's step id; ``None`` for the project's own source."""
        return self._checkout.id if self._checkout is not None else None

    @property
    def build_id(self) -> str:
        return BUILD_PREFIX + self.name

    @property
    def built(self) -> bool:
        return self._builder is not None

    def build(self, builder: Builder) -> "Repo":
        """Built by ``builder`` in every variant of the project: ``CsCMake(DEBUG, RELEASE)``."""
        if self._builder is not None:
            raise ProjectError(f"{self.name}: build() said twice")
        self._builder = builder
        return self

    def depends_on(self, *items: "Repo | Provided", use: Use = Use.BUILD) -> "Repo":
        """Its builds need theirs (the same variant): built after them, against their install; or packages of a
        provider (``tpl["fmt"]``): its builds after they are there. ``use``: to be built against (its consumers need
        them too), only to build it (``Use.BUILD_ONLY``), or for its tests only (``Use.TEST``); ``Use.SOURCE``: its
        builds read the sources of a repository (its checkout, in ``<workspace>/src/<name>``), built or not. One call
        per use."""
        for item in items:
            if isinstance(item, Provided):
                self._depends_on_provided(item, use)
                continue
            repo = item
            if repo._project is not self._project:
                raise ProjectError(f"{self.name}: depends on {repo.name}, a repository of another project")
            if repo is self:
                raise ProjectError(f"{self.name}: depends on itself")
            if use is Use.SOURCE and repo.checkout_id is None:
                raise ProjectError(
                    f"{self.name}: depends on the sources of {repo.name}, the project itself: no checkout"
                )
            said = self._uses.get(id(repo))
            if said is not None and said is not use:
                raise ProjectError(f"{self.name}: depends on {repo.name} for {said.value} and for {use.value}")
            if said is None:
                self._depends_on.append(repo)
                self._uses[id(repo)] = use
        return self

    def _depends_on_provided(self, provided: "Provided", use: Use) -> None:
        provider = provided.provider
        if use is Use.SOURCE:
            raise ProjectError(f"{self.name}: depends on the sources of {provider.name}, a provider: it has packages")
        if provider._project is not self._project:
            raise ProjectError(f"{self.name}: depends on {provider.name}, a provider of another project")
        for package in provided.packages:
            said = self._provided.get((provider.name, package))
            if said is not None and said is not use:
                raise ProjectError(
                    f"{self.name}: depends on {package} of {provider.name} for {said.value} and for {use.value}"
                )
            self._provided.setdefault((provider.name, package), use)

    def system(
        self,
        *,
        apt: Sequence[str] = (),
        software: Sequence[SystemSoftware] = (),
        when: On = ANY,
        use: Use = Use.BUILD,
    ) -> "Repo":
        """What its builds need of the system, there before them: packages of Ubuntu (``apt``, their exact names), and
        ``software`` with the project's own scripts, in the order it is installed (``SystemSoftware``: for what no
        package manager gives at the version needed). Installed on a runner; looked for on a developer's machine
        before anything else runs, the command to install what is missing said. ``when``: for the builds it matches
        only, ``On(compiler=Compiler.CLANG)``. ``use``: its consumers need it too (the default: a library it links,
        what it runs with), recorded in the release; or not (``Use.BUILD_ONLY``, ``Use.TEST``). One call per use and
        condition."""
        if isinstance(apt, str) or isinstance(software, SystemSoftware) or not (apt or software):
            raise ProjectError(f"{self.name}: system(apt=[...], software=[...]): a list of packages, or of software")
        if use is Use.SOURCE:
            raise ProjectError(f"{self.name}: system(use=Use.SOURCE): packages have no sources here")
        names = _apt_names(self.name, apt)
        problem = next((found for s in software if (found := s.problem()) is not None), None)
        if problem is not None:
            raise ProjectError(f"{self.name}: system: {problem}")
        self._system.append((SystemNeed(names, when, tuple(software)), use))
        return self

    def _needs(self) -> tuple[str, ...]:
        """The steps its builds need of the repositories it depends on: their builds, or the checkout of sources."""
        needs = (d.checkout_id if self._uses[id(d)] is Use.SOURCE else d.build_id for d in self._depends_on)
        return tuple(n for n in needs if n is not None)

    def _uses_of(self, use: Use) -> tuple[tuple[str, str], ...]:
        """The providers' packages it depends on for ``use``: ``(provider, package)``."""
        return tuple(k for k, u in self._provided.items() if u is use)

    def _dependencies(self, use: Use) -> tuple[str, ...]:
        return tuple(r.name for r in self._depends_on if self._uses[id(r)] is use)

    def publish(self, package: Package = Package.BINARIES, *, version: str | None = None) -> "Repo":
        """In the project's release, as ``package``; a repository not published is built and used, not released.
        ``version``: the package's, when the CMake version file it installs says another (or none); by default
        read from that file."""
        if self._published is not None:
            raise ProjectError(f"{self.name}: publish() said twice")
        if version is not None and not version.strip():
            raise ProjectError(f"{self.name}: publish(version=) empty")
        self._published = package
        self._version = version
        return self

    def deployment(self, name: str) -> DeploymentOf:
        """In the project's release, the deployment ``name`` its build makes with csCMake (``cs_deployment(<name>
        ...)``): an archive per variant and configuration it is made in (``CONFIGS``), for the machines that run it.
        With or without ``publish``: that is for who builds against it. Its name is unique in the repository. Its smoke
        tests: ``.smoke(...)``."""
        return _deployment(self.name, name, self._deployments)

    def folder(self, path: str) -> Folder:
        """A folder of it, for a consumer: ``p.consumer("fmtSample", folder=fmt.folder("sample"), ...)``."""
        return _folder(self._project, self if self._checkout is not None else None, path)


class Consumer:
    """A consumer of the project's packages (``Project.consumer``). Its methods return it, so they chain."""

    def __init__(self, project: "Project", name: str, source: Folder, checkouts: tuple[Repo, ...]) -> None:
        self._project = project
        self.name = name
        self._source = source
        self._checkouts = checkouts
        self._builder: CsCMake | None = None
        self._depends_on: list[Repo] = []
        self._provided: list[tuple[str, str]] = []  # (provider, package), in the order said
        self._system: list[SystemNeed] = []
        self._deployments: list[DeploymentOf] = []

    def build(self, builder: CsCMake) -> "Consumer":
        """Built with csCMake in every variant of the project: ``CsCMake(RELEASE)``, the layout ``standalone``."""
        if self._builder is not None:
            raise ProjectError(f"{self.name}: build() said twice")
        if not isinstance(builder, CsCMake):
            raise ProjectError(f"{self.name}: a consumer is built with CsCMake")
        if builder.checks:
            raise ProjectError(f"{self.name}: no quality checks of a consumer (checks=)")
        if all(r._checkout is None or r._checkout.folder not in builder.requires for r in self._checkouts):
            raise ProjectError(
                f"{self.name}: built with {builder.name}, which needs <workspace>/{builder.requires[0]}: the repository"
                " there is not one of its checkouts= (Project.consumer)"
            )
        self._builder = builder
        return self

    def depends_on(self, *items: "Repo | Provided") -> "Consumer":
        """What it is built against: packages of this project (each one published) and of its providers
        (``tpl["fmt"]``). Those they depend on come with them, and what each declares it needs of the system; nothing
        else is there."""
        for item in items:
            project = item.provider._project if isinstance(item, Provided) else item._project
            if project is not self._project:
                name = item.provider.name if isinstance(item, Provided) else item.name
                raise ProjectError(f"{self.name}: depends on {name}, of another project")
            if isinstance(item, Provided):
                self._provided += [(item.provider.name, p) for p in item.packages]
            elif item not in self._depends_on:
                self._depends_on.append(item)
        return self

    def system(self, *, apt: Sequence[str], when: On = ANY) -> "Consumer":
        """What its own sources need of the system, beside what its packages declare: packages of Ubuntu, by their exact
        names. ``when``: for the builds it matches only, ``On(compiler=Compiler.CLANG)``. One call per condition."""
        if isinstance(apt, str) or not apt:
            raise ProjectError(f"{self.name}: system(apt=[...]): a list of packages")
        self._system.append(SystemNeed(_apt_names(self.name, apt), when))
        return self

    def deployment(self, name: str) -> DeploymentOf:
        """The deployment ``name`` its build makes with csCMake (``cs_deployment(<name> ...)``): not released, started
        by its smoke tests, ``.smoke(...)``. Its name is unique in the consumer."""
        return _deployment(self.name, name, self._deployments)


@dataclass(frozen=True)
class Provided:
    """Packages of a provider, as a repository depends on them (``Repo.depends_on``)."""

    provider: "Provider"
    packages: tuple[str, ...]


class Provider:
    """Another project's release the repositories build against (``Project.provider``): its packages by name,
    ``tpl["fmt", "eigen3"]`` or ``tpl.package("fmt", "eigen3")``; those they depend on come with them."""

    def __init__(
        self, project: "Project", name: str, version: str, variant: Callable[[Variant], Sequence[str]] | None
    ) -> None:
        self._project = project
        self.name = name
        self.version = version
        self._variant = variant

    def __getitem__(self, names: str | tuple[str, ...]) -> Provided:
        return self.package(*((names,) if isinstance(names, str) else names))

    def package(self, *names: str) -> Provided:
        if not names or not all(n.strip() for n in names):
            raise ProjectError(f'{self.name}: no package named (provider["name"])')
        return Provided(self, tuple(dict.fromkeys(names)))


class Project:
    """A project: its name, its variants, and its repositories (``repo``, ``self_repo``), csCMake one of them.
    ``git``: where its repositories are (``<git>/<name>.git``), unless a repository names its own ``url``.
    ``depth``: of every repository's checkout (1: the last commit; a developer's ``cs-workspace.local.toml`` can change
    it), unless a repository names its own. ``version``: of its releases, the final one (``1.2.0``;
    a release candidate is a tag, ``v1.2.0-rc1``, not a version here), needed to publish.
    ``avoid``: when a provider has no package of a variant of the project, the most compatible one is taken; how it
    may differ (``Difference``), in the order the differences are avoided, the others after in their default order:
    by default the machine's own code first (``GENERIC``), then the compiler; ``avoid=(Difference.COMPILER,)``: the
    same compiler first."""

    def __init__(
        self,
        name: str,
        *,
        variants: Sequence[Variant],
        git: str | None = None,
        depth: int | None = None,
        version: str | None = None,
        avoid: Sequence[Difference] = (),
    ) -> None:
        if not variants:
            raise ProjectError(f"{name}: no variant to build")
        if len(set(avoid)) != len(avoid):
            raise ProjectError(f"{name}: avoid= names a difference twice")
        self.name = name
        self.version = version
        self._variants = tuple(variants)
        self._git = git.rstrip("/") if git is not None else None
        self._depth = depth
        self._repos: list[Repo] = []
        self._consumers: list[Consumer] = []
        self._providers: list[Provider] = []
        self._avoid = avoid_order(avoid)

    def repo(
        self,
        name: str,
        *,
        ref: str,
        url: str | None = None,
        folder: PurePosixPath | None = None,
        depth: int | None = None,
    ) -> Repo:
        """A repository checked out at ``ref`` in ``<workspace>/src/<name>`` (a built one is there), or in ``folder``
        (a builder's requirement: csCMake in ``toolbox.cscmake.FOLDER``)."""
        place = folder if folder is not None else Area.SRC.folder / name
        checkout = self._checkout(name, ref, url, place, depth if depth is not None else self._depth)
        return self._add(Repo(self, name, FromCheckout(name), checkout))

    def provider(
        self, name: str, *, version: str, variant: Callable[[Variant], Sequence[str]] | None = None
    ) -> Provider:
        """The release ``version`` of the project ``name`` (its manifest's): its packages, by name, are what the
        repositories depend on; the providers it is built against come with them, each in the version its release
        names. Declaring one of those (no repository naming its packages) sets its version (checked against the
        chain's) and its ``variant`` there. ``variant``: the provider's variants for one of this project, best first
        (the first one built is taken); by default this project's own, else the most compatible one. Where the
        release is: the GitHub release of its tag ``v<version>``, in its repository beside this project's
        (``<git>/<name>``); or a folder of this machine (``[providers.<name>] folder`` in
        ``cs-workspace.local.toml``)."""
        if any(p.name == name for p in self._providers):
            raise ProjectError(f"{self.name}: the provider {name!r} is declared twice")
        if not version.strip():
            raise ProjectError(f"{self.name}: the provider {name!r} has no version")
        provider = Provider(self, name, version, variant)
        self._providers.append(provider)
        return provider

    def self_repo(self) -> Repo:
        """The project's own source, the folder of its script: built in place, not checked out."""
        return self._add(Repo(self, self.name, THE_PROJECT, None))

    def folder(self, path: str) -> Folder:
        """A folder of the project, for a consumer: ``p.folder("samples/fmt")``."""
        return _folder(self, None, path)

    def consumer(self, name: str, *, folder: Folder, checkouts: Sequence[Repo]) -> Consumer:
        """A folder taken as a CMake project of its own, as a user of the project's packages has it: a library's sample.
        Can it be built with what they declare, and does the result run? ``folder``: of a repository
        (``fmt.folder("sample")``) or of the project (``p.folder("samples/fmt")``). ``checkouts``: the repositories
        in its workspace's ``src/``, csCMake first of all; nothing is there but what is said here and in
        ``depends_on``.

        It is copied out of its repository, the project's packages taken as just made, and built on a clean machine with
        its compiler, CMake and Ninja (Ubuntu: a container of the bare system, Docker needed; macOS: this machine, what
        was added to it out of reach; Windows: the runner, without what it adds to the environment). The deployments it
        makes run on another one. It is never released, nor a provider only consumers use said in the release.

        In a generated workflow always, before the release; on a developer's machine with ``run -p smoke``."""
        if _CONSUMER_NAME.fullmatch(name) is None:
            raise ProjectError(f"{self.name}: consumer {name!r}: letters, digits, . - and _")
        if (
            name == self.name
            or any(o.name == name for o in self._repos)
            or any(c.name == name for c in self._consumers)
        ):
            raise ProjectError(f"{self.name}: the name of the consumer {name!r} is taken")
        for other in (folder.project, *(r._project for r in checkouts)):
            if other is not self:
                raise ProjectError(f"{name}: a folder or a checkout of another project, {other.name}")
        own = next((r.name for r in checkouts if r._checkout is None), None)
        if own is not None:
            raise ProjectError(f"{name}: checkouts={own}, the project itself: not a checkout")
        self._consumers.append(Consumer(self, name, folder, tuple(dict.fromkeys(checkouts))))
        return self._consumers[-1]

    def _add(self, repo: Repo) -> Repo:
        if any(r.name == repo.name for r in self._repos) or any(c.name == repo.name for c in self._consumers):
            raise ProjectError(f"{self.name}: the repository {repo.name!r} is declared twice")
        self._repos.append(repo)
        return repo

    def _checkout(self, name: str, ref: str, url: str | None, folder: PurePosixPath, depth: int | None) -> Checkout:
        if url is None:
            if self._git is None:
                raise ProjectError(f"{self.name}: no url for {name!r} (the project's git= or the repository's url=)")
            url = f"{self._git}/{name}.git"
        return Checkout(
            id=name,
            title=f"{name} {ref}",
            url=url,
            ref=ref,
            folder=folder,
            depth=depth,
            tags=frozenset({ProjectTag.CHECKOUT}),
        )

    # --- compiled ---

    def steps(self) -> tuple[Step, ...]:
        """What is needed of the system, first: missing, nothing else runs. Then the repositories' checkouts, per
        variant the providers' packages, the builds, in the order declared, and its part of the release."""
        self._check()
        checkouts = [r._checkout for r in self._repos if r._checkout is not None]
        system = self._system_steps()
        systems = {s.variant for s in system}
        builds = {
            (variant, repo.name): repo._builder.step(
                id=repo.build_id,
                source=repo._source,
                variant=variant,
                needs=(
                    *self._in(repo._builder.requires),
                    *((PROVIDE_ID,) if repo._provided else ()),
                    *((SYSTEM_ID,) if variant in systems else ()),
                    *repo._needs(),
                ),
                tags=frozenset({ProjectTag.BUILD}),
            )
            for variant in self._variants
            for repo in self._repos
            if repo._builder is not None
        }
        return (
            *system,
            *checkouts,
            *self._provide_steps(),
            *builds.values(),
            *self._release_steps(),
            *self._consumer_steps(),
            *self._smoke_steps(),
            *self._quality_steps(),
        )

    def _smoke_steps(self) -> list[SmokeStep]:
        """The smoke tests of each deployment, in every variant whose system has a program to start."""
        steps = []
        for variant in self._variants:
            for d, consumer in (
                *((d, None) for r in self._repos for d in r._deployments),
                *((d, CONSUMER_PREFIX + c.name) for c in self._consumers for d in c._deployments),
            ):
                for test in d.tests:
                    command = test.command if variant.platform is None else test.command_on(variant.platform.host)
                    if command is None:
                        continue
                    name = d.deployment.named_in(self.name)
                    machines = ", here and on a clean machine" if consumer is None else ", on another clean machine"
                    steps.append(
                        SmokeStep(
                            id=smoke_id(name, test),
                            title=f"smoke test of {name}"
                            + (f", {test.name}" if test.name else "")
                            + (machines if test.clean else ""),
                            scope=PerVariant(variant),
                            tags=frozenset({ProjectTag.SMOKE}),
                            project=self.name,
                            deployment=d.deployment,
                            consumer=consumer,
                            test=test,
                            command=command,
                        )
                    )
        return steps

    def _quality_steps(self) -> list[QualityStep]:
        """The checks of each repository asking for some, in every variant that can; one of them is the workflow's."""
        asking = [(r, r._builder.checks) for r in self._repos if r._builder is not None and r._builder.checks]
        if not asking:
            return []
        chosen = workflow_variant(self._variants)
        if chosen is None:
            names = ", ".join(r.name for r, _ in asking)
            raise ProjectError(
                f"{self.name}: quality checks asked ({names}), and no variant can run them: Linux, Clang, Ninja"
                " Multi-Config"
            )
        return [
            QualityStep(
                id=QUALITY_PREFIX + repo.name,
                title=f"quality of {repo.name}: {', '.join(c.value for c in checks)}",
                scope=PerVariant(variant),
                tags=frozenset({ProjectTag.QUALITY}),
                group=ProjectTag.QUALITY,
                needs=(repo.build_id,),
                repo=repo.name,
                build=repo.build_id,
                checks=checks,
                in_workflow=variant == chosen,
            )
            for variant in self._variants
            if can_check(variant.platform)
            for repo, checks in asking
        ]

    def _consumer_steps(self) -> list[ConsumerStep]:
        """Each consumer in every variant, with the packages of the project it is built against and, of the providers,
        those it names and those they need."""
        published = {p.repo: p for p in self.published()}
        builds = {r.name: r.build_id for r in self._repos}
        steps = []
        for variant in self._variants:
            for c in self._consumers:
                assert c._builder is not None  # checked
                packages = _closure([r.name for r in c._depends_on], published)
                provided = [*c._provided, *(u for p in packages for u in p.uses)]
                needed = needed_by(c._system, variant.platform, c.name)
                for p in packages:
                    needed += needed_by(p.system, variant.platform, p.repo)
                checkout = c._source.repo.checkout_id if c._source.repo is not None else None
                build = c._builder.step(
                    id=CONSUMER_PREFIX + c.name, source=THE_PROJECT, variant=variant, needs=(), tags=frozenset()
                )
                steps.append(
                    ConsumerStep(
                        id=CONSUMER_PREFIX + c.name,
                        title=f"consumer {c.name}, built on a clean machine",
                        scope=PerVariant(variant),
                        tags=frozenset({ProjectTag.SMOKE}),
                        project=self.name,
                        version=self.version or NO_VERSION,
                        name=c.name,
                        source=FolderOf(checkout, c._source.path),
                        build=replace(build, source_name=c._source.path.name),
                        checkouts=tuple(i for r in c._checkouts if (i := r.checkout_id) is not None),
                        packages=tuple((p.repo, builds[p.repo]) for p in packages),
                        needed=needed,
                        deployments=tuple(d.deployment.name for d in c._deployments),
                        requests=self._requests(variant, self._providers, provided),
                        system=system_of(variant),
                        avoid=self._avoid,
                        host=self._host,
                    )
                )
        return steps

    @property
    def _host(self) -> str | None:
        """Where the providers' repositories are."""
        return web_url(self._git) if self._git is not None else None

    def _requests(
        self, variant: Variant, providers: Sequence[Provider], packages: Sequence[tuple[str, str]]
    ) -> tuple[ProviderRequest, ...]:
        """``packages``, ``(provider, package)``, of ``providers``: one without any is asked for its version and its
        variants, when the chain reaches it."""
        return tuple(
            ProviderRequest(
                provider.name,
                provider.version,
                tuple(dict.fromkeys(package for name, package in packages if name == provider.name)),
                tuple(provider._variant(variant)) if provider._variant is not None else None,
            )
            for provider in providers
        )

    def _providers_built_with(self) -> list[Provider]:
        """Those of the repositories, and those nobody names (of the chain): not the ones only consumers use."""
        named = {name for r in self._repos for name, _ in r._provided}
        tried = {name for c in self._consumers for name, _ in c._provided}
        return [p for p in self._providers if p.name in named or p.name not in tried]

    def _provide_steps(self) -> list[Step]:
        """Per variant, one step for every provider: the packages the repositories name, the recipe's choice of
        variant."""
        providers = self._providers_built_with()
        if not providers:
            return []
        packages = [k for r in self._repos for k in r._provided]
        return [
            ProvideStep(
                id=PROVIDE_ID,
                title=f"providers: {', '.join(p.name for p in providers)}",
                scope=PerVariant(variant),
                tags=frozenset({ProjectTag.PROVIDE}),
                requests=self._requests(variant, providers, packages),
                system=system_of(variant),
                avoid=self._avoid,
                host=self._host,
            )
            for variant in self._variants
        ]

    def _system_steps(self) -> list[SystemStep]:
        """Per variant, what the repositories need of the system for it; a project with providers has the step anyway:
        what their packages need is in their manifests."""
        steps = []
        for variant in self._variants:
            own = Needed()
            for repo in self._repos:
                own += needed_by((need for need, _ in repo._system), variant.platform, repo.name)
            if not own and not self._providers_built_with():
                continue
            steps.append(
                SystemStep(
                    id=SYSTEM_ID,
                    title="what the system has",
                    scope=PerVariant(variant),
                    tags=frozenset({ProjectTag.PROVIDE}),
                    own=own,
                )
            )
        return steps

    def _release_steps(self) -> list[Step]:
        published, deployments = self.published(), self.deployments()
        if not published and not deployments:
            return []
        if self.version is None:
            names = ", ".join((*(p.repo for p in published), *(f"the deployment {d.name}" for d in deployments)))
            raise ProjectError(f"{self.name}: publishes {names} and has no version (Project(..., version=...))")
        if is_prerelease(self.version):
            raise ProjectError(
                f"{self.name}: version {self.version}: a recipe says the final version, without -rc...; a release"
                " candidate is its tag, v<version>-rc1"
            )
        folder = f"{self.name}-{self.version}"
        if any(v.name == folder for v in self._variants):
            raise ProjectError(f"{self.name}: the release folder {folder!r} is a variant's: another name or version")
        providers = tuple((p.name, p.version) for p in self._providers_built_with())
        expected = expected_release(self.name, self.version, published, self._variants, dict(providers), deployments)
        if expected.value is None:
            error = expected.errors[0]
            raise ProjectError(f"{self.name}: {error.message} ({error.hint})" if error.hint else error.message)
        by_name = {r.name: r for r in self._repos}
        sources = tuple(SourceOf(r.name, r.checkout_id) for r in self._repos)
        cscmake = next(iter(self._in((CSCMAKE,))), None)
        tags = frozenset({ProjectTag.RELEASE})
        steps: list[Step] = []
        for variant in self._variants:
            made = [p for p in published if expected.value.makes(variant.name, p.repo)]
            steps += [
                PackageStep(
                    id=PACKAGE_PREFIX + p.repo,
                    title=f"package {p.repo}",
                    scope=PerVariant(variant),
                    tags=tags,
                    project=self.name,
                    version=self.version,
                    repo=p.repo,
                    kind=p.package,
                    build=by_name[p.repo].build_id,
                    part=variant.name if p.package is Package.BINARIES else system_of(variant),
                    repository=by_name[p.repo].checkout_id or by_name[p.repo].build_id,
                    package_version=by_name[p.repo]._version,
                )
                for p in made
            ]
            steps += [
                DeploymentStep(
                    id=DEPLOYMENT_PREFIX + d.named_in(self.name),
                    title=f"deployment {d.name} of {d.repo}",
                    scope=PerVariant(variant),
                    tags=tags | {ProjectTag.SMOKE},
                    project=self.name,
                    version=self.version,
                    deployment=d,
                    build=by_name[d.repo].build_id,
                    repository=by_name[d.repo].checkout_id or by_name[d.repo].build_id,
                )
                for d in deployments
            ]
            steps.append(
                RecordStep(
                    id=RECORD_ID,
                    title=f"release manifest of {self.name} {self.version}, this variant's part",
                    scope=PerVariant(variant),
                    tags=tags,
                    project=self.name,
                    version=self.version,
                    packages=tuple(p.repo for p in made),
                    sources=sources,
                    cscmake=cscmake,
                    deployments=tuple(d.named_in(self.name) for d in deployments),
                )
            )
        steps.append(
            ReleaseStep(
                id=RELEASE_ID,
                title=f"release {self.name} {self.version}",
                tags=tags,
                project=self.name,
                version=self.version,
                published=published,
                variants=self._variants,
                providers=providers,
                deployments=deployments,
            )
        )
        return steps

    def _in(self, folders: Sequence[PurePosixPath]) -> tuple[str, ...]:
        """The checkouts of the repositories in ``folders``."""
        return tuple(r._checkout.id for r in self._repos if r._checkout is not None and r._checkout.folder in folders)

    def deployments(self) -> tuple[Deployment, ...]:
        return tuple(d.deployment for r in self._repos for d in r._deployments)

    def published(self) -> tuple[Published, ...]:
        self._check()
        return tuple(
            Published(
                r.name,
                r._published,
                r._dependencies(Use.BUILD),
                r._uses_of(Use.BUILD),
                tuple(need for need, use in r._system if use is Use.BUILD),
            )
            for r in self._repos
            if r._published is not None
        )

    def recipe(
        self,
        *,
        steps: Sequence[Step] = (),
        profiles: Sequence[Profile] | None = None,
        extensions: Sequence[Extension] = (),
        rules: Sequence[PlanRule] = (),
        triggers: Triggers = ON_DEMAND,
        retry: Retry | None = RETRIED,
        csorchestrator: InstallFrom | None = None,
        free_disk_space: bool = False,
    ) -> Recipe:
        """The recipe of the project, with the profiles of every project (``standard_profiles``). ``retry``: the
        workflow that runs again the jobs GitHub had no runner for (``Recipe.retry``); ``csorchestrator``: the one
        its workflow installs (``Recipe.csorchestrator``); ``free_disk_space``: on its runners first, for a large
        build (``Recipe.free_disk_space``).

        By hand, of types outside ``csorchestrator.api``, which may change in any version: ``steps``, after the
        project's, and the ``extensions`` that handle them; ``rules`` of the plan; ``profiles``, in place of
        ``standard_profiles()`` (beside them: ``(*standard_profiles(), mine)``)."""
        return Recipe(
            name=self.name,
            steps=(*self.steps(), *steps),
            profiles=standard_profiles() if profiles is None else tuple(profiles),
            extensions=tuple(extensions),
            rules=tuple(rules),
            triggers=triggers,
            retry=retry,
            csorchestrator=csorchestrator,
            free_disk_space=free_disk_space,
            published=self.published(),
        )

    def _check(self) -> None:
        for repo in self._repos:
            unbuilt = [d.name for d in repo._depends_on if not d.built and repo._uses[id(d)] is not Use.SOURCE]
            if unbuilt:
                raise ProjectError(
                    f"{repo.name}: depends on {', '.join(unbuilt)}, not built (build()); its sources"
                    " only: use=Use.SOURCE"
                )
            if not repo.built and (repo._depends_on or repo._provided or repo._system):
                raise ProjectError(f"{repo.name}: depends on others but is not built (build())")
            if repo._published is not None and not repo.built:
                raise ProjectError(f"{repo.name}: published but not built (build())")
            if repo._deployments and not repo.built:
                raise ProjectError(
                    f"{repo.name}: a deployment, {repo._deployments[0].deployment.name}, but not built (build())"
                )
            builder = repo._builder
            missing = [f for f in builder.requires if not self._in((f,))] if builder is not None else []
            if builder is not None and missing:
                raise ProjectError(
                    f"{repo.name}: built with {builder.name}, which needs <workspace>/{missing[0]}, and no"
                    f" repository is there (repo(..., folder={str(missing[0])!r}))"
                )
        for consumer in self._consumers:
            if consumer._builder is None:
                raise ProjectError(f"{consumer.name}: a consumer not built (build(CsCMake(RELEASE)))")
            private = [r.name for r in consumer._depends_on if r._published is None]
            if private:
                raise ProjectError(
                    f"{consumer.name}: depends on {', '.join(private)}, not published (publish()): a user has no"
                    " package of it"
                )
        cycle = _a_cycle(self._repos)
        if cycle:
            raise ProjectError(f"{self.name}: a cycle of dependencies: {' -> '.join(r.name for r in cycle)}")


def _closure(names: Sequence[str], published: Mapping[str, Published]) -> list[Published]:
    """The packages ``names`` and those they are built against, each once."""
    found: dict[str, Published] = {}
    waiting = list(names)
    while waiting:
        name = waiting.pop(0)
        if name not in found and name in published:  # one not published is an error of the release
            found[name] = published[name]
            waiting += published[name].depends
    return list(found.values())


def _a_cycle(repos: Sequence[Repo]) -> list[Repo]:
    """A cycle of ``depends_on``, from its first repository back to it; empty: none."""
    done: set[int] = set()

    def visit(repo: Repo, path: list[Repo]) -> list[Repo]:
        if repo in path:
            return [*path[path.index(repo) :], repo]
        if id(repo) in done:
            return []
        for dependency in repo._depends_on:
            found = visit(dependency, [*path, repo])
            if found:
                return found
        done.add(id(repo))
        return []

    for repo in repos:
        found = visit(repo, [])
        if found:
            return found
    return []
