from dataclasses import dataclass
from pathlib import PurePosixPath

import pytest

from csorchestrator.api.project import Project, ProjectError, ProjectTag
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.cscmake_build import (
    THE_PROJECT,
    BuildOrder,
    BuildSource,
    CsCMakeBuild,
    FromCheckout,
    name_sources,
)
from csorchestrator.domain.package import Package, Published, Use
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Step
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE, CsCMake

LINUX = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
MAC = cscmake.variant(Host.MACOS, OsVersion.MACOS_15, Architecture.ARM64, Compiler.APPLE_CLANG, Generator.NINJA)
GIT = "https://example.com/org"
CSCMAKE = "csCMake"


def _project(*, with_cscmake: bool = True, **more: object) -> Project:
    fields: dict[str, object] = {"variants": (LINUX, MAC), "git": GIT}
    p = Project("libs", **(fields | more))  # type: ignore[arg-type]
    if with_cscmake:
        p.repo(CSCMAKE, ref="v1.4.0", url="https://example.com/tools/csCMake.git", folder=cscmake.FOLDER)
    return p


def _libs() -> Project:
    p = _project()
    eigen = p.repo("eigen3", ref="v5").build(CsCMake(RELEASE)).publish(Package.HEADERS)
    fmt = p.repo("fmt", ref="v12").build(CsCMake(DEBUG, RELEASE)).publish()
    p.repo("fmt-eigen", ref="main").build(CsCMake(RELEASE)).depends_on(eigen, fmt).publish(Package.HEADERS)
    return p


def _builds(steps: tuple[Step, ...]) -> list[CsCMakeBuild]:
    return [s for s in steps if isinstance(s, CsCMakeBuild)]


def test_a_checkout_per_repository_in_src_cscmake_in_its_folder() -> None:
    checkouts = [s for s in _libs().steps() if isinstance(s, Checkout)]
    assert [(c.id, c.url, c.ref, c.folder) for c in checkouts] == [
        (CSCMAKE, "https://example.com/tools/csCMake.git", "v1.4.0", PurePosixPath("csCMake")),
        ("eigen3", f"{GIT}/eigen3.git", "v5", PurePosixPath("src/eigen3")),
        ("fmt", f"{GIT}/fmt.git", "v12", PurePosixPath("src/fmt")),
        ("fmt-eigen", f"{GIT}/fmt-eigen.git", "main", PurePosixPath("src/fmt-eigen")),
    ]
    assert all(c.tags == {ProjectTag.CHECKOUT} for c in checkouts)


def test_a_build_per_variant_needing_cscmake_and_its_dependencies() -> None:
    builds = _builds(_libs().steps())
    assert [(b.id, b.scope) for b in builds] == [
        (f"build/{name}", PerVariant(variant)) for variant in (LINUX, MAC) for name in ("eigen3", "fmt", "fmt-eigen")
    ]
    fmt_eigen = builds[2]
    assert fmt_eigen.source == FromCheckout("fmt-eigen") and fmt_eigen.configurations() == (RELEASE,)
    assert fmt_eigen.needs == ("fmt-eigen", CSCMAKE, "build/eigen3", "build/fmt")
    assert all(b.tags == {ProjectTag.BUILD} for b in builds)


def test_the_steps_make_a_plan() -> None:
    plan = make_plan(name_sources(_libs().steps(), "libs"), ALL)
    assert plan.ok, plan.diagnostics


def test_the_recipe_records_what_is_published_and_adds_steps_by_hand() -> None:
    p = _libs()
    extra = Checkout(id="docs", url=f"{GIT}/docs.git", ref="main", folder=PurePosixPath("docs"))
    recipe = p.recipe(steps=(extra,))
    assert recipe.name == "libs" and recipe.steps[-1] == extra
    assert recipe.published == (
        Published("eigen3", Package.HEADERS),
        Published("fmt", Package.BINARIES),
        Published("fmt-eigen", Package.HEADERS, ("eigen3", "fmt")),
    )


def test_a_dependency_for_the_tests_only() -> None:
    """Built first as any dependency; recorded apart: its consumers do not need it."""
    p = _project()
    catch2 = p.repo("Catch2", ref="v3").build(CsCMake(DEBUG, RELEASE)).publish()
    fmt = p.repo("fmt", ref="v12").build(CsCMake(DEBUG, RELEASE)).publish()
    p.repo("spdlog", ref="v1").build(CsCMake(RELEASE)).depends_on(fmt).depends_on(catch2, use=Use.TEST).publish()
    spdlog = next(b for b in _builds(p.steps()) if b.id == "build/spdlog")
    assert spdlog.needs[-2:] == ("build/fmt", "build/Catch2")  # both built first
    assert p.recipe().published[2] == Published(
        "spdlog", Package.BINARIES, ("fmt",)
    )  # Catch2: for its tests, not its consumers
    with pytest.raises(ProjectError, match="spdlog2: depends on fmt for build and for test"):
        p.repo("spdlog2", ref="v1").depends_on(fmt).depends_on(fmt, use=Use.TEST)
    p.repo("spdlog3", ref="v1").depends_on(fmt, fmt)  # said again for the same use: once


def test_a_repository_not_built_is_only_checked_out() -> None:
    p = _project()
    p.repo("data", ref="main")
    assert [s.id for s in p.steps()] == [CSCMAKE, "data"]


def test_the_projects_own_source_is_built_in_place() -> None:
    p = _project()
    fmt = p.repo("fmt", ref="v12").build(CsCMake(RELEASE))
    app = p.self_repo().build(CsCMake(DEBUG, RELEASE, order=BuildOrder.BY_CONFIGURATION)).depends_on(fmt).publish()
    assert app.checkout_id is None and app.build_id == "build/libs"
    (built,) = [b for b in _builds(p.steps()) if b.id == app.build_id and b.scope == PerVariant(LINUX)]
    assert built.source == THE_PROJECT and built.order is BuildOrder.BY_CONFIGURATION
    assert built.needs == (CSCMAKE, "build/fmt")


def test_a_url_and_a_depth_of_a_repository_its_own() -> None:
    p = _project(depth=1)
    p.repo("a", ref="main")
    p.repo("b", ref="main", url="git@elsewhere:b.git", depth=0)
    by_id = {s.id: s for s in p.steps() if isinstance(s, Checkout)}
    assert (by_id["a"].depth, by_id["b"].depth, by_id["b"].url) == (1, 0, "git@elsewhere:b.git")


@pytest.mark.parametrize(
    "mistake",
    [
        pytest.param(lambda p: p.repo("fmt", ref="a") and p.repo("fmt", ref="b"), id="declared twice"),
        pytest.param(lambda p: p.repo("fmt", ref="a").build(CsCMake()), id="no configuration"),
        pytest.param(lambda p: p.repo("fmt", ref="a").build(CsCMake(DEBUG)).build(CsCMake(RELEASE)), id="built twice"),
        pytest.param(lambda p: p.repo("fmt", ref="a").publish().publish(), id="published twice"),
        pytest.param(lambda p: (r := p.repo("fmt", ref="a")).depends_on(r), id="depends on itself"),
        pytest.param(
            lambda p: p.repo("fmt", ref="a").depends_on(_project().repo("x", ref="a")), id="another project's"
        ),
    ],
)
def test_a_mistake_when_it_is_made(mistake: object) -> None:
    with pytest.raises(ValueError):  # ProjectError, or the builder's
        mistake(_project())  # type: ignore[operator]


def test_no_url_without_the_projects_git() -> None:
    p = _project(git=None, with_cscmake=False)
    with pytest.raises(ProjectError, match="no url for 'fmt'"):
        p.repo("fmt", ref="main")


def test_builds_without_cscmake() -> None:
    p = _project(with_cscmake=False)
    p.repo("fmt", ref="main").build(CsCMake(RELEASE))
    _compiled_mistake(p, "fmt: built with csCMake, which needs <workspace>/csCMake, and no repository is there")


def test_a_checkout_only_project_needs_no_cscmake() -> None:
    p = _project(with_cscmake=False)
    p.repo("data", ref="main")
    assert [s.id for s in p.steps()] == ["data"]


def test_no_variant() -> None:
    with pytest.raises(ProjectError, match="no variant"):
        _project(variants=())


def _compiled_mistake(p: Project, match: str) -> None:
    with pytest.raises(ProjectError, match=match):
        p.recipe()


def test_a_dependency_not_built() -> None:
    p = _project()
    fmt = p.repo("fmt", ref="main")
    p.repo("app", ref="main").build(CsCMake(RELEASE)).depends_on(fmt)
    _compiled_mistake(p, "app: depends on fmt, not built")


def test_dependencies_of_a_repository_not_built() -> None:
    p = _project()
    fmt = p.repo("fmt", ref="main").build(CsCMake(RELEASE))
    p.repo("app", ref="main").depends_on(fmt)
    _compiled_mistake(p, "app: depends on others but is not built")


def test_published_but_not_built() -> None:
    p = _project()
    p.repo("fmt", ref="main").publish()
    _compiled_mistake(p, "fmt: published but not built")


def test_a_cycle() -> None:
    p = _project()
    a = p.repo("a", ref="main").build(CsCMake(RELEASE))
    b = p.repo("b", ref="main").build(CsCMake(RELEASE)).depends_on(a)
    c = p.repo("c", ref="main").build(CsCMake(RELEASE)).depends_on(b)
    a.depends_on(c)
    _compiled_mistake(p, "a cycle of dependencies: a -> c -> b -> a")


@dataclass(frozen=True)
class _Script:
    """A builder of another kind: a script, needing a tool of its own."""

    name: str = "script"
    requires: tuple[PurePosixPath, ...] = (PurePosixPath("tools/runner"),)

    def step(
        self, *, id: str, source: BuildSource, variant: Variant, needs: tuple[str, ...], tags: frozenset[str]
    ) -> Step:
        return Step(id=id, needs=needs, tags=tags, scope=PerVariant(variant))


def test_another_builder_needs_its_own_folders_not_cscmake() -> None:
    p = _project(with_cscmake=False, variants=(LINUX,))
    p.repo("runner", ref="v1", folder=PurePosixPath("tools/runner"))
    p.repo("app", ref="main").build(_Script())
    (built,) = [s for s in p.steps() if s.id == "build/app"]
    assert built.needs == ("runner",) and built.scope == PerVariant(LINUX)
