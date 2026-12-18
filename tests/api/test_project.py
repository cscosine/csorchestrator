from dataclasses import dataclass
from pathlib import PurePosixPath

import pytest

from csorchestrator.api.project import Project, ProjectError, ProjectTag, StandardProfile, standard_profiles
from csorchestrator.application.graph import dependency_graph
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.cscmake_build import (
    THE_PROJECT,
    BuildOrder,
    BuildSource,
    CsCMakeBuild,
    FromCheckout,
    name_sources,
)
from csorchestrator.domain.package import Deployment, Package, Published, Use
from csorchestrator.domain.packaging import (
    DeploymentStep,
    PackageStep,
    PackagingCode,
    RecordStep,
    ReleaseStep,
    SourceOf,
)
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.platform import Architecture, Compiler, Difference, Generator, Host, OsVersion
from csorchestrator.domain.profile import ALL, Profile, Selection, TagTarget
from csorchestrator.domain.provide_step import ProvideStep
from csorchestrator.domain.providing import ProviderRequest
from csorchestrator.domain.quality import Check
from csorchestrator.domain.scope import COMMON, PerVariant, Variant
from csorchestrator.domain.step import Step
from csorchestrator.domain.system import On, Scripts, SystemNeed, SystemSoftware
from csorchestrator.domain.system_step import SystemStep
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE, CsCMake

LINUX = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
MAC = cscmake.variant(Host.MACOS, OsVersion.MACOS_15, Architecture.ARM64, Compiler.APPLE_CLANG, Generator.NINJA)
CLANG_MULTI = cscmake.variant(
    Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.CLANG, Generator.NINJA_MULTI_CONFIG
)
GIT = "https://example.com/org"
CSCMAKE = "csCMake"


def _project(*, with_cscmake: bool = True, **more: object) -> Project:
    fields: dict[str, object] = {"variants": (LINUX, MAC), "git": GIT, "version": "1.2.0"}
    p = Project("libs", **(fields | more))  # type: ignore[arg-type]
    if with_cscmake:
        p.repo(CSCMAKE, ref="v1.4.0", url="https://example.com/tools/csCMake.git")
    return p


def _libs(**more: object) -> Project:
    p = _project(**more)  # type: ignore[arg-type]
    eigen = p.repo("eigen3", ref="v5").build(CsCMake(RELEASE)).publish(Package.HEADERS)
    fmt = p.repo("fmt", ref="v12").build(CsCMake(DEBUG, RELEASE)).publish()
    p.repo("fmt-eigen", ref="main").build(CsCMake(RELEASE)).depends_on(eigen, fmt).publish(Package.HEADERS)
    return p


def _builds(steps: tuple[Step, ...]) -> list[CsCMakeBuild]:
    return [s for s in steps if isinstance(s, CsCMakeBuild)]


def test_a_checkout_per_repository_in_src_cscmake_too() -> None:
    checkouts = [s for s in _libs().steps() if isinstance(s, Checkout)]
    assert [(c.id, c.url, c.ref, c.folder) for c in checkouts] == [
        (CSCMAKE, "https://example.com/tools/csCMake.git", "v1.4.0", PurePosixPath("src/csCMake")),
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


def test_the_standard_profiles_select_by_the_projects_tags() -> None:
    """checkout: the checkouts; checkout-build: and the providers, the builds; build: the providers, the builds;
    release: the packages, the deployments, the records, the release; quality: the checks; smoke: the deployments and
    their smoke tests."""
    p = _libs(variants=(LINUX, MAC, CLANG_MULTI))
    app = p.repo("app", ref="main").build(CsCMake(RELEASE, checks=(Check.TIDY,)))
    app.depends_on(p.provider("tpbl", version="1.0.0")["fmt"]).deployment("app").smoke("bin/app")
    steps = name_sources(p.steps(), "libs")
    profiles = {profile.name: profile for profile in standard_profiles()}
    assert list(profiles) == list(StandardProfile)
    expected = {
        StandardProfile.CHECKOUT: {ProjectTag.CHECKOUT},
        StandardProfile.CHECKOUT_BUILD: {ProjectTag.CHECKOUT, ProjectTag.PROVIDE, ProjectTag.BUILD},
        StandardProfile.BUILD: {ProjectTag.PROVIDE, ProjectTag.BUILD},
        StandardProfile.RELEASE: {ProjectTag.RELEASE},
        StandardProfile.QUALITY: {ProjectTag.QUALITY},
        StandardProfile.SMOKE: {ProjectTag.SMOKE},
    }
    for name, tags in expected.items():
        plan = make_plan(steps, profiles[name])
        assert plan.value is not None, plan.diagnostics
        chosen = {e.step.key for e in plan.value.selected}
        archives = {s.key for s in steps if isinstance(s, DeploymentStep) and name == StandardProfile.SMOKE}
        assert chosen == archives | {s.key for s in steps if s.tags & tags}, name


def test_a_recipe_has_the_standard_profiles_unless_it_says_others() -> None:
    mine = Profile(name="mine", selections=(Selection(target=TagTarget(ProjectTag.BUILD)),))
    assert _libs().recipe().profiles == standard_profiles()
    assert _libs().recipe(profiles=(*standard_profiles(), mine)).profiles == (*standard_profiles(), mine)
    assert _libs().recipe(profiles=()).profiles == ()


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


LINUX_CLANG = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.CLANG, Generator.NINJA)


def test_per_variant_a_package_of_each_published_repository_then_the_record() -> None:
    """Binaries in every variant; headers in the first variant of each system only."""
    steps = _libs_in(LINUX, LINUX_CLANG, MAC).steps()
    release = [(s.id, s.scope.variant.name) for s in steps if isinstance(s, PackageStep | RecordStep)]  # type: ignore[attr-defined]
    assert release == [
        ("package/eigen3", LINUX.name),
        ("package/fmt", LINUX.name),
        ("package/fmt-eigen", LINUX.name),
        ("release-manifest", LINUX.name),
        ("package/fmt", LINUX_CLANG.name),
        ("release-manifest", LINUX_CLANG.name),
        ("package/eigen3", MAC.name),
        ("package/fmt", MAC.name),
        ("package/fmt-eigen", MAC.name),
        ("release-manifest", MAC.name),
    ]
    assert all(s.tags == {ProjectTag.RELEASE} for s in steps if isinstance(s, PackageStep | RecordStep))
    assert {s.group for s in steps if isinstance(s, PackageStep)} == {"package"}  # one row in the tree
    assert {s.group for s in steps if isinstance(s, RecordStep)} == {None}


def test_a_package_after_its_build_named_by_its_variant_or_system() -> None:
    steps = _libs_in(LINUX, MAC).steps()
    packages = {(s.id, s.scope): s for s in steps if isinstance(s, PackageStep)}
    fmt = packages["package/fmt", PerVariant(LINUX)]
    eigen = packages["package/eigen3", PerVariant(MAC)]
    assert (fmt.project, fmt.version, fmt.kind, fmt.needs) == ("libs", "1.2.0", Package.BINARIES, ("build/fmt",))
    assert (fmt.part, fmt.repository, fmt.built_from()) == (LINUX.name, "fmt", "fmt")
    assert (eigen.kind, eigen.part) == (Package.HEADERS, "macos")
    assert fmt.folder == PurePosixPath("release", LINUX.name, "fmt")


def test_a_record_needs_its_variants_packages_and_names_every_source() -> None:
    p = _libs_in(LINUX)
    p.repo("data", ref="main")  # not built: its source is recorded too
    record = next(s for s in p.steps() if isinstance(s, RecordStep))
    assert record.packages == ("eigen3", "fmt", "fmt-eigen")
    assert record.needs == ("package/eigen3", "package/fmt", "package/fmt-eigen")
    assert record.sources == tuple(SourceOf(name, name) for name in (CSCMAKE, "eigen3", "fmt", "fmt-eigen", "data"))
    assert record.cscmake == CSCMAKE and not record.in_graph
    assert record.file == PurePosixPath("release", LINUX.name, f"libs-1.2.0-{LINUX.name}.csOrchestratorManifestPart")


def test_the_release_last_after_every_variants_part() -> None:
    p = _libs_in(LINUX, MAC)
    release = p.steps()[-1]
    assert isinstance(release, ReleaseStep) and release.scope == COMMON and release.needs == ("release-manifest",)
    assert (release.folder, release.variants) == (PurePosixPath("release/libs-1.2.0"), (LINUX, MAC))
    assert release.tags == {ProjectTag.RELEASE}
    assert release.published == p.published() and not release.in_graph
    plan = make_plan(name_sources(p.steps(), "libs"), ALL).value
    assert plan is not None and plan.entries[-1].step == release  # after both variants' parts


def test_a_deployment_in_every_variant_before_the_record() -> None:
    """Released without a package too: an application is for who runs it, not for who builds against it."""
    p = _project(variants=(LINUX, MAC))
    app = p.self_repo().build(CsCMake(RELEASE))
    assert app.deployment("app").deployment == Deployment("app", "libs")
    steps = p.steps()
    found = [s for s in steps if isinstance(s, DeploymentStep)]
    assert [(s.id, s.scope) for s in found] == [("deployment/app", PerVariant(v)) for v in (LINUX, MAC)]
    assert found[0].needs == ("build/libs",) and found[0].tags == {ProjectTag.RELEASE, ProjectTag.SMOKE}
    assert found[0].folder == PurePosixPath("release", LINUX.name, "deployments", "app")
    record = next(s for s in steps if isinstance(s, RecordStep))
    assert (record.packages, record.deployments, record.needs) == ((), ("app",), ("deployment/app",))
    release = steps[-1]
    assert isinstance(release, ReleaseStep) and release.deployments == (Deployment("app", "libs"),)
    assert make_plan(name_sources(steps, "libs"), ALL).ok


def test_the_mistakes_of_a_deployment() -> None:
    p = _project(variants=(LINUX,))
    app = p.repo("app", ref="main").build(CsCMake(RELEASE))
    app.deployment("viewer")
    with pytest.raises(ProjectError, match="app: the deployment 'viewer' said twice"):
        app.deployment("viewer")
    with pytest.raises(ProjectError, match="'my-app': a letter, then letters"):
        app.deployment("my-app")
    p.repo("data", ref="main").deployment("files")
    _compiled_mistake(p, "data: a deployment, files, but not built")
    unversioned = _project(version=None)
    unversioned.repo("app", ref="main").build(CsCMake(RELEASE)).deployment("app")
    _compiled_mistake(unversioned, "publishes the deployment app and has no version")


def test_the_same_deployment_of_two_repositories() -> None:
    """A name is unique in its repository: the project's own is by its name alone, another's has the repository's."""
    p = _project(variants=(LINUX,))
    for repo in (p.self_repo(), p.repo("csLie", ref="main"), p.repo("csCamera", ref="main")):
        repo.build(CsCMake(RELEASE)).deployment("sample")
    steps = p.steps()
    names = ["sample", "csLie-sample", "csCamera-sample"]
    assert [s.id for s in steps if isinstance(s, DeploymentStep)] == [f"deployment/{n}" for n in names]
    assert next(s for s in steps if isinstance(s, RecordStep)).deployments == tuple(names)
    assert make_plan(name_sources(steps, "libs"), ALL).ok


def test_a_deployment_of_a_build_that_makes_none() -> None:
    p = _project(variants=(LINUX,))
    p.self_repo().build(_Script(requires=())).deployment("app")
    plan = make_plan(name_sources(p.steps(), "libs"), ALL)
    assert [d.code for d in plan.errors] == [PackagingCode.BUILD_DEPLOYS_NOTHING]


def test_a_release_folder_named_as_a_variant() -> None:
    p = _project(variants=(Variant("libs-1.2.0"),))
    p.repo("data", ref="main")
    p.self_repo().build(_Script(requires=())).publish()
    _compiled_mistake(p, "the release folder 'libs-1.2.0' is a variant's")


def test_the_projects_own_source_in_a_record_and_its_package() -> None:
    p = _project(variants=(LINUX,))
    p.self_repo().build(CsCMake(RELEASE)).publish()
    steps = p.steps()
    (package,) = [s for s in steps if isinstance(s, PackageStep)]
    (record,) = [s for s in steps if isinstance(s, RecordStep)]
    assert package.repository == "build/libs"  # the graph's node of the project
    assert record.sources == (SourceOf(CSCMAKE, CSCMAKE), SourceOf("libs", None))


def test_a_packages_version_given_by_the_recipe() -> None:
    """When its CMake files say another (opencv's): by default ``None``, read from them."""
    p = _project(variants=(LINUX,))
    p.repo("opencv", ref="5.1.0").build(CsCMake(RELEASE)).publish(version="5.1.0")
    p.repo("fmt", ref="v12").build(CsCMake(RELEASE)).publish()
    versions = {s.repo: s.package_version for s in p.steps() if isinstance(s, PackageStep)}
    assert versions == {"opencv": "5.1.0", "fmt": None}
    with pytest.raises(ProjectError, match="empty"):
        p.repo("zstd", ref="v1").publish(version=" ")


def test_publishing_needs_a_version() -> None:
    p = _project(version=None)
    p.repo("fmt", ref="main").build(CsCMake(RELEASE)).publish()
    _compiled_mistake(p, r"libs: publishes fmt and has no version \(Project\(\.\.\., version=\.\.\.\)\)")


def test_a_published_repository_built_against_one_not_published() -> None:
    p = _project()
    fmt = p.repo("fmt", ref="main").build(CsCMake(RELEASE))
    p.repo("app", ref="main").build(CsCMake(RELEASE)).depends_on(fmt).publish()
    _compiled_mistake(p, "app is published and depends on fmt, which is not")


def _libs_in(*variants: Variant) -> Project:
    p = _project(variants=variants)
    eigen = p.repo("eigen3", ref="v5").build(CsCMake(RELEASE)).publish(Package.HEADERS)
    fmt = p.repo("fmt", ref="v12").build(CsCMake(DEBUG, RELEASE)).publish()
    p.repo("fmt-eigen", ref="main").build(CsCMake(RELEASE)).depends_on(eigen, fmt).publish(Package.HEADERS)
    return p


def test_a_repository_not_built_is_only_checked_out() -> None:
    p = _project()
    p.repo("data", ref="main")
    assert [s.id for s in p.steps()] == [CSCMAKE, "data"]


def test_the_projects_own_source_is_built_in_place() -> None:
    p = _project()
    fmt = p.repo("fmt", ref="v12").build(CsCMake(RELEASE)).publish()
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
    _compiled_mistake(p, "fmt: built with csCMake, which needs <workspace>/src/csCMake, and no repository is there")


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
    checks: tuple[Check, ...] = ()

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


ORIN_24 = cscmake.orin_variants()[2]
LINUX_MULTI = cscmake.variant(
    Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA_MULTI_CONFIG
)


def _consumer(*variants: Variant) -> tuple[Project, list[ProvideStep]]:
    p = _project(variants=variants)
    tpl = p.provider("tpbl", version="1.0.0")
    core = p.repo("csCore", ref="main").build(CsCMake(DEBUG, RELEASE)).depends_on(tpl["fmt", "eigen3"])
    core.depends_on(tpl.package("Catch2"), use=Use.TEST)
    p.repo("csLie", ref="main").build(CsCMake(RELEASE)).depends_on(core, tpl["eigen3"])
    return p, [s for s in p.steps() if isinstance(s, ProvideStep)]


def test_a_provider_a_step_per_variant_before_the_builds_using_it() -> None:
    """Both spellings name packages; a test-only package is provided too (the tests are built here)."""
    p, provides = _consumer(LINUX, MAC)
    assert [(s.id, s.scope) for s in provides] == [("provide", PerVariant(LINUX)), ("provide", PerVariant(MAC))]
    linux = provides[0]
    assert linux.requests == (ProviderRequest("tpbl", "1.0.0", ("fmt", "eigen3", "Catch2")),)
    assert linux.system == "linux"
    assert linux.tags == {ProjectTag.PROVIDE}
    assert linux.folders == () and linux.host == GIT
    builds = {b.id: b for b in _builds(p.steps()) if b.scope == PerVariant(LINUX)}
    assert "provide" in builds["build/csCore"].needs and "provide" in builds["build/csLie"].needs
    assert make_plan(name_sources(p.steps(), "libs"), ALL).ok


def test_the_recipe_chooses_a_providers_variant_and_declares_one_of_the_chain() -> None:
    """csqt6's case: a few Qt variants for every consumer; reached through tpbl, declared for its variant only."""
    p, _ = _consumer(LINUX, MAC)
    p.provider("csqt6", version="6.11.1", variant=lambda v: ("qt-linux",) if v == LINUX else ("qt-mac", "qt-any"))
    provides = [s for s in p.steps() if isinstance(s, ProvideStep)]
    assert [s.requests[1] for s in provides] == [
        ProviderRequest("csqt6", "6.11.1", (), ("qt-linux",)),
        ProviderRequest("csqt6", "6.11.1", (), ("qt-mac", "qt-any")),
    ]


def test_a_published_repository_records_the_providers_packages_it_is_built_against() -> None:
    """Not those for its tests: its consumers need the others, and the providers' versions with them."""
    p, _ = _consumer(LINUX)
    next(r for r in p._repos if r.name == "csCore").publish()
    assert p.published()[0].uses == (("tpbl", "fmt"), ("tpbl", "eigen3"))
    (release,) = [s for s in p.steps() if isinstance(s, ReleaseStep)]
    assert release.providers == (("tpbl", "1.0.0"),)


def test_the_order_a_providers_variant_differences_are_avoided() -> None:
    _, provides = _consumer(LINUX)
    assert provides[0].avoid == tuple(Difference)  # by default the machine's own code first
    p = _project(avoid=(Difference.COMPILER,))
    p.repo("app", ref="main").build(CsCMake(RELEASE)).depends_on(p.provider("tpbl", version="1.0.0")["fmt"])
    (provide, _) = [s for s in p.steps() if isinstance(s, ProvideStep)]
    assert provide.avoid[:2] == (Difference.COMPILER, Difference.GENERIC)
    with pytest.raises(ProjectError, match="names a difference twice"):
        _project(avoid=(Difference.COMPILER, Difference.COMPILER))


@pytest.mark.parametrize(
    ("mistake", "match"),
    [
        (lambda p: p.provider("tpbl", version="1") and p.provider("tpbl", version="2"), "declared twice"),
        (lambda p: p.provider("tpbl", version=" "), "has no version"),
        (lambda p: p.provider("tpbl", version="1").package(), "no package named"),
        (
            lambda p: (
                p.repo("a", ref="m")
                .depends_on((t := p.provider("t", version="1"))["x"])
                .depends_on(t["x"], use=Use.TEST)
            ),
            "depends on x of t for build and for test",
        ),
        (lambda p: p.repo("a", ref="m").depends_on(_project().provider("t", version="1")["x"]), "another project"),
    ],
)
def test_a_providers_mistake_when_it_is_made(mistake: object, match: str) -> None:
    with pytest.raises(ProjectError, match=match):
        mistake(_project())  # type: ignore[operator]


def test_a_repository_using_a_provider_is_built() -> None:
    p = _project()
    p.repo("app", ref="main").depends_on(p.provider("tpbl", version="1.0.0")["fmt"])
    _compiled_mistake(p, "app: depends on others but is not built")


def test_the_sources_of_a_repository_not_built() -> None:
    """OpenCV's extra modules: the checkout before the builds that read it, in the record of every variant, nothing for
    the consumers."""
    p = _project()
    contrib = p.repo("opencv_contrib", ref="v5")
    p.repo("opencv", ref="v5").build(CsCMake(RELEASE)).depends_on(contrib, use=Use.SOURCE).publish()
    steps = p.steps()
    assert make_plan(name_sources(steps, "libs"), ALL).ok
    assert {b.needs for b in _builds(steps)} == {("opencv", "csCMake", "opencv_contrib")}
    assert "opencv_contrib" in dependency_graph(steps).needs["opencv"]
    assert p.published()[0].depends == ()
    records = [s for s in steps if isinstance(s, RecordStep)]
    assert records and all("opencv_contrib" in [source.repo for source in r.sources] for r in records)


def test_sources_are_a_repositorys_checkout() -> None:
    p = _project()
    core = p.repo("core", ref="v1").build(CsCMake(RELEASE))
    with pytest.raises(ProjectError, match="the project itself"):
        core.depends_on(p.self_repo(), use=Use.SOURCE)
    with pytest.raises(ProjectError, match="a provider"):
        core.depends_on(p.provider("tpbl", version="1.0.0")["fmt"], use=Use.SOURCE)
    with pytest.raises(ProjectError, match="packages have no sources"):
        core.system(apt=["gperf"], use=Use.SOURCE)


def test_the_system_packages_of_a_repository() -> None:
    """A step per Linux variant before its builds; the needs of its consumers are released, the others are not."""
    clang = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.CLANG, Generator.NINJA)
    p = _project(variants=(LINUX, clang, MAC))
    core = p.repo("csCore", ref="main").build(CsCMake(RELEASE)).publish()
    core.system(apt=["libomp-dev"], when=On(compiler=Compiler.CLANG)).system(apt=["gperf"], use=Use.BUILD_ONLY)
    core.system(apt=["xvfb"], use=Use.TEST)
    by_variant = {s.variant: s for s in p.steps() if isinstance(s, SystemStep)}
    names = {v: [n.name for n in s.own.apt] for v, s in by_variant.items()}
    assert names == {LINUX: ["gperf", "xvfb"], clang: ["libomp-dev", "gperf", "xvfb"]}
    needs = {b.scope: b.needs for b in _builds(p.steps())}
    assert "system" in needs[PerVariant(clang)] and "system" not in needs[PerVariant(MAC)]
    assert p.published()[0].system == (SystemNeed(("libomp-dev",), On(compiler=Compiler.CLANG)),)
    core.depends_on(p.provider("tpbl", version="1.0.0")["fmt"], use=Use.BUILD_ONLY)
    assert p.published()[0].uses == ()
    assert [s.id for s in p.steps()][:4] == ["system", "system", "system", "csCMake"]  # before the checkouts
    # with a provider in every variant: what its packages need is in its manifest
    for wrong in ([], ["vim-"], "libomp-dev"):
        with pytest.raises(ProjectError, match="system"):
            core.system(apt=wrong)


def test_the_software_of_a_repository() -> None:
    """In every variant of a system it has scripts for, in the order said, and released as it is written."""
    cuda = SystemSoftware("CUDA", "13.3.1", linux=Scripts("true", "x"), windows=Scripts("exit 0", "y"))
    cudnn = SystemSoftware("cuDNN", "9.24.0", linux=Scripts("true", "x"))
    p = _project(variants=(LINUX, MAC))
    opencv = p.repo("opencv", ref="main").build(CsCMake(RELEASE)).publish().system(software=[cuda, cudnn])
    (step,) = [s for s in p.steps() if isinstance(s, SystemStep)]
    assert step.variant == LINUX and [s.title for s in step.own.software] == ["CUDA 13.3.1", "cuDNN 9.24.0"]
    assert {s.by for s in step.own.software} == {"opencv"}
    assert p.published()[0].system == (SystemNeed(software=(cuda, cudnn)),)
    none, empty = SystemSoftware("CUDA", "13.3.1"), SystemSoftware("CUDA", "1", linux=Scripts("", "x"))
    for wrong in ([], cuda, [none], [empty], [SystemSoftware("a b", "1", linux=Scripts("x", "y"))]):
        with pytest.raises(ProjectError, match="system"):
            opencv.system(software=wrong)  # type: ignore[arg-type]


def test_the_version_is_the_final_one() -> None:
    """A candidate is a tag: the same recipe, the same commit, for it and for the final."""
    p = Project("libs", variants=(LINUX,), git="https://github.com/org", version="1.2.0-rc1")
    p.repo("csCMake", ref="v1.4.0")
    p.repo("fmt", ref="v12").build(CsCMake(RELEASE)).publish()
    with pytest.raises(ProjectError, match="says the final version"):
        p.steps()
