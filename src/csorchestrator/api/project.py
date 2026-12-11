"""The project API, its first part (plan B13): a recipe written as repositories and their relations, compiled to the
steps of the domain::

    p = Project("libs", variants=(linux_gcc, windows_vs), git="https://github.com/me")
    p.repo("csCMake", ref="v1.4.0", folder=cscmake.FOLDER)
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
builder requires (csCMake's: ``<workspace>/csCMake``; csCMake is a repository as any other, checked out, not built);
a dependency for the tests only (``Use.TEST``) is built first as well, and is not one its consumers need;
in the order the repositories are declared. The project's own
source (``self_repo``) is built in place. The steps are tagged by kind (``ProjectTag``) for the profiles, and mix with
steps written by hand (``recipe(steps=...)``; ``Repo.checkout_id`` / ``build_id`` to name them as needs).

A mistake is a ``ProjectError`` when it is made (a repository declared twice, built twice, a dependency on another
project's repository) or when the project is compiled (a dependency on a repository not built, a cycle, a folder a
builder requires that no repository is in, something published by a project without a version). Publishing is
recorded (``Recipe.published``, with the repositories each is built against) and makes, per variant, the steps of the
variant's part of the release (``domain.packaging``), tagged ``release``: the package of each published repository
the variant makes (``package/<name>``, after its build), then the variant's part of the release manifest, its record
(``release-manifest``); then, common, the release made of every variant's part (``release``, in
``<workspace>/release/<project>-<version>``).
"""

from collections.abc import Sequence
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Protocol

from csorchestrator.api.extension import Extension
from csorchestrator.api.recipe import Recipe
from csorchestrator.backends.github_workflow import ON_DEMAND, Triggers
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.cscmake_build import THE_PROJECT, BuildSource, FromCheckout
from csorchestrator.domain.package import Package, Published, Use
from csorchestrator.domain.packaging import (
    PACKAGE_PREFIX,
    RECORD_ID,
    RELEASE_ID,
    PackageStep,
    RecordStep,
    ReleaseStep,
    SourceOf,
)
from csorchestrator.domain.plan import PlanRule
from csorchestrator.domain.profile import Profile
from csorchestrator.domain.release import expected_release, system_of
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Step
from csorchestrator.domain.workspace import CSCMAKE, Area

BUILD_PREFIX = "build/"


class ProjectTag(StrEnum):
    """The tags of the steps a project compiles to, by kind (a profile selects them: ``tag:checkout``)."""

    CHECKOUT = "checkout"
    BUILD = "build"
    RELEASE = "release"


class ProjectError(ValueError):
    """A mistake in a project's description, found before any step runs."""


class Builder(Protocol):
    """How a repository is built (``Repo.build``): csCMake's (``toolbox.cscmake.CsCMake``); others to come (a plain
    CMake, Qt's configure)."""

    @property
    def name(self) -> str:
        """For the messages: ``csCMake``."""
        ...

    @property
    def requires(self) -> tuple[PurePosixPath, ...]:
        """The folders of the workspace its builds need (csCMake's: ``csCMake``): the repositories there are needs of
        each build."""
        ...

    def step(
        self, *, id: str, source: BuildSource, variant: Variant, needs: tuple[str, ...], tags: frozenset[str]
    ) -> Step:
        """The build of ``source`` in ``variant``."""
        ...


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
        self._published: Package | None = None
        self._version: str | None = None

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

    def depends_on(self, *repos: "Repo", use: Use = Use.BUILD) -> "Repo":
        """Its builds need theirs (the same variant): built after them, against their install; ``use``: to be built
        against (its consumers need them too), or for its tests only (``Use.TEST``). One call per use."""
        for repo in repos:
            if repo._project is not self._project:
                raise ProjectError(f"{self.name}: depends on {repo.name}, a repository of another project")
            if repo is self:
                raise ProjectError(f"{self.name}: depends on itself")
            said = self._uses.get(id(repo))
            if said is not None and said is not use:
                raise ProjectError(f"{self.name}: depends on {repo.name} for {said.value} and for {use.value}")
            if said is None:
                self._depends_on.append(repo)
                self._uses[id(repo)] = use
        return self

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


class Project:
    """A project: its name, its variants, and its repositories (``repo``, ``self_repo``), csCMake one of them.
    ``git``: where its repositories are (``<git>/<name>.git``), unless a repository names its own ``url``.
    ``depth``: of every repository's checkout (1: the last commit; a developer's ``cs-workspace.local.toml`` can change
    it), unless a repository names its own. ``version``: of its releases (``1.2.0-rc1``), needed to publish."""

    def __init__(
        self,
        name: str,
        *,
        variants: Sequence[Variant],
        git: str | None = None,
        depth: int | None = None,
        version: str | None = None,
    ) -> None:
        if not variants:
            raise ProjectError(f"{name}: no variant to build")
        self.name = name
        self.version = version
        self._variants = tuple(variants)
        self._git = git.rstrip("/") if git is not None else None
        self._depth = depth
        self._repos: list[Repo] = []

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

    def self_repo(self) -> Repo:
        """The project's own source, the folder of its script: built in place, not checked out."""
        return self._add(Repo(self, self.name, THE_PROJECT, None))

    def _add(self, repo: Repo) -> Repo:
        if any(r.name == repo.name for r in self._repos):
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
        """The repositories' checkouts, then per variant the builds, in the order declared, then per variant its part
        of the release."""
        self._check()
        checkouts = [r._checkout for r in self._repos if r._checkout is not None]
        builds = [
            repo._builder.step(
                id=repo.build_id,
                source=repo._source,
                variant=variant,
                needs=(*self._in(repo._builder.requires), *(d.build_id for d in repo._depends_on)),
                tags=frozenset({ProjectTag.BUILD}),
            )
            for variant in self._variants
            for repo in self._repos
            if repo._builder is not None
        ]
        return (*checkouts, *builds, *self._release_steps())

    def _release_steps(self) -> list[Step]:
        published = self.published()
        if not published:
            return []
        if self.version is None:
            names = ", ".join(p.repo for p in published)
            raise ProjectError(f"{self.name}: publishes {names} and has no version (Project(..., version=...))")
        folder = f"{self.name}-{self.version}"
        if any(v.name == folder for v in self._variants):
            raise ProjectError(f"{self.name}: the release folder {folder!r} is a variant's: another name or version")
        expected = expected_release(self.name, self.version, published, self._variants)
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
            )
        )
        return steps

    def _in(self, folders: Sequence[PurePosixPath]) -> tuple[str, ...]:
        """The checkouts of the repositories in ``folders``."""
        return tuple(r._checkout.id for r in self._repos if r._checkout is not None and r._checkout.folder in folders)

    def published(self) -> tuple[Published, ...]:
        self._check()
        return tuple(
            Published(r.name, r._published, r._dependencies(Use.BUILD)) for r in self._repos if r._published is not None
        )

    def recipe(
        self,
        *,
        steps: Sequence[Step] = (),
        profiles: Sequence[Profile] = (),
        extensions: Sequence[Extension] = (),
        rules: Sequence[PlanRule] = (),
        triggers: Triggers = ON_DEMAND,
    ) -> Recipe:
        """The recipe of the project: its steps, then ``steps`` written by hand."""
        return Recipe(
            name=self.name,
            steps=(*self.steps(), *steps),
            profiles=tuple(profiles),
            extensions=tuple(extensions),
            rules=tuple(rules),
            triggers=triggers,
            published=self.published(),
        )

    def _check(self) -> None:
        for repo in self._repos:
            unbuilt = [d.name for d in repo._depends_on if not d.built]
            if unbuilt:
                raise ProjectError(f"{repo.name}: depends on {', '.join(unbuilt)}, not built (build())")
            if not repo.built and repo._depends_on:
                raise ProjectError(f"{repo.name}: depends on others but is not built (build())")
            if repo._published is not None and not repo.built:
                raise ProjectError(f"{repo.name}: published but not built (build())")
            builder = repo._builder
            missing = [f for f in builder.requires if not self._in((f,))] if builder is not None else []
            if builder is not None and missing:
                raise ProjectError(
                    f"{repo.name}: built with {builder.name}, which needs <workspace>/{missing[0]}, and no"
                    f" repository is there (repo(..., folder={str(missing[0])!r}))"
                )
        cycle = _a_cycle(self._repos)
        if cycle:
            raise ProjectError(f"{self.name}: a cycle of dependencies: {' -> '.join(r.name for r in cycle)}")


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
