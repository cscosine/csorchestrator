"""A consumer of the project's packages: what the recipe says and the steps it compiles to."""

from pathlib import Path, PurePosixPath

import pytest

from csorchestrator.api.project import Project, ProjectError, ProjectTag, Repo, StandardProfile, standard_profiles
from csorchestrator.domain.consumer_step import ConsumerStep, ConsumerStepCode, FolderOf
from csorchestrator.domain.cscmake_build import Layout, name_sources
from csorchestrator.domain.package import Use
from csorchestrator.domain.packaging import RecordStep, ReleaseStep
from csorchestrator.domain.plan import make_plan
from csorchestrator.domain.platform import Compiler
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.provide_step import ProvideStep, choose_providers
from csorchestrator.domain.quality import Check
from csorchestrator.domain.scope import PerVariant
from csorchestrator.domain.smoke_step import CLEAN_ONLY, HERE_ONLY, SmokeSetting, SmokeStep
from csorchestrator.domain.step import Step
from csorchestrator.domain.system import On, Scripts, SystemSoftware
from csorchestrator.domain.system_step import SystemStep
from csorchestrator.toolbox.commands import Commands
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE, CsCMake
from tests.backends.test_local_release import CLANG, LINUX


def _project(version: str | None = "1.2.0") -> tuple[Project, Repo]:
    p = Project("libs", variants=(LINUX, CLANG), git="https://github.com/org", version=version)
    return p, p.repo("csCMake", ref="v2.0.0")


def _steps(p: Project, kind: type[Step]) -> list[Step]:
    return [s for s in p.steps() if isinstance(s, kind)]


def _consumers(p: Project) -> list[ConsumerStep]:
    return [s for s in p.steps() if isinstance(s, ConsumerStep)]


def test_a_sample_in_every_variant_with_what_its_packages_need() -> None:
    p, cs_cmake = _project()
    tpbl = p.provider("tpbl", version="1.0.0")
    eigen = p.repo("eigen", ref="main").build(CsCMake(RELEASE)).publish().system(apt=["libomp-dev"])
    p.repo("other", ref="main").build(CsCMake(RELEASE)).publish().system(apt=["libother-dev"])
    lie = p.repo("csLie", ref="main").build(CsCMake(RELEASE)).publish().depends_on(eigen, tpbl["fmt"])
    lie.depends_on(tpbl["catch2"], use=Use.TEST).system(apt=["libtool"], use=Use.BUILD_ONLY)
    sample = p.consumer("csLieSample", folder=lie.folder("a/sample"), checkouts=[cs_cmake])
    sample.build(CsCMake(RELEASE)).depends_on(lie).system(apt=["zlib1g-dev"], when=On(compiler=Compiler.GCC))
    sample.deployment("sample").smoke("bin/csLieSample")

    gcc, clang = _consumers(p)
    assert (gcc.id, gcc.scope) == ("consumer/csLieSample", PerVariant(LINUX)) and gcc.tags == {ProjectTag.SMOKE}
    assert gcc.source == FolderOf("csLie", PurePosixPath("a/sample"))
    assert gcc.packages == (("csLie", "build/csLie"), ("eigen", "build/eigen"))  # and those it is built against
    assert gcc.needs == ("csLie", "csCMake", "build/csLie", "build/eigen")
    assert [(r.name, r.packages) for r in gcc.requests] == [("tpbl", ("fmt",))]  # not what the tests need
    assert [n.name for n in gcc.needed.apt] == ["zlib1g-dev", "libomp-dev"]
    assert [n.name for n in clang.needed.apt] == ["libomp-dev"]
    assert gcc.build.layout is Layout.STANDALONE and gcc.build.source_name == "sample"
    assert gcc.out == PurePosixPath("consumers", LINUX.name, "csLieSample")
    assert all("zlib1g-dev" not in str(s) for s in _steps(p, SystemStep))  # the builds' own system has none of it

    (test, _) = (s for s in p.steps() if isinstance(s, SmokeStep))
    assert (test.id, test.needs) == ("smoke/csLieSample-sample", ("consumer/csLieSample",))
    assert test.archives == PurePosixPath("consumers", LINUX.name, "csLieSample/sample") and not test.here
    assert dict(test.settings())[SmokeSetting.MACHINES] == CLEAN_ONLY


def test_never_released_and_on_request_here_only() -> None:
    p, cs_cmake = _project()
    fmt = p.repo("fmt", ref="main").build(CsCMake(RELEASE)).publish()
    sample = p.consumer("fmtSample", folder=fmt.folder("sample"), checkouts=[cs_cmake])
    sample.build(CsCMake(RELEASE)).depends_on(fmt).deployment("sample").smoke("bin/a")
    steps = p.steps()
    assert p.deployments() == ()
    assert all(not s.deployments for s in steps if isinstance(s, RecordStep | ReleaseStep))
    smoke = next(x for x in standard_profiles() if x.name == StandardProfile.SMOKE)
    for profile, expected in (
        (ALL, 0),
        (ALL.for_workflow(), 2),
        (smoke, 2),
    ):  # smoke: with no deployment of the project
        plan = make_plan(name_sources(steps, "libs"), profile).value
        assert plan is not None and sum(isinstance(e.step, ConsumerStep) for e in plan.selected) == expected


def test_a_provider_only_consumers_use_is_not_in_the_release() -> None:
    p, cs_cmake = _project()
    tpbl, qt = p.provider("tpbl", version="1.0.0"), p.provider("csqt6", version="6.12.0")
    p.provider("of-the-chain", version="3.0.0")  # nobody names it: for its version
    lie = p.repo("csLie", ref="main").build(CsCMake(RELEASE)).publish().depends_on(tpbl["fmt"])
    sample = p.consumer("csLieSample", folder=p.folder("samples/lie"), checkouts=[cs_cmake])
    sample.build(CsCMake(RELEASE)).depends_on(lie, qt["qt6"])
    (release,) = (s for s in p.steps() if isinstance(s, ReleaseStep))
    assert release.providers == (("tpbl", "1.0.0"), ("of-the-chain", "3.0.0"))
    (provide, _) = (s for s in p.steps() if isinstance(s, ProvideStep))
    assert [r.name for r in provide.requests] == ["tpbl", "of-the-chain"]  # the builds do not find Qt
    consumer = _consumers(p)[0]
    assert {r.name: r.packages for r in consumer.requests} == {
        "tpbl": ("fmt",),
        "csqt6": ("qt6",),
        "of-the-chain": (),
    }
    (chosen,) = choose_providers([consumer], {"csqt6": Path("/qt")})
    assert isinstance(chosen, ConsumerStep) and chosen.folders  # a developer's release, as for the builds


def test_of_providers_only() -> None:
    """Nothing of the project published: no version needed, no step of providers."""
    p, cs_cmake = _project(version=None)
    sample = p.consumer("s", folder=p.folder("sample"), checkouts=[cs_cmake]).build(CsCMake(RELEASE))
    sample.depends_on(p.provider("qt", version="6")["qt6"])
    sample.deployment("sample").smoke("bin/a", clean=False)
    kinds = [type(s).__name__ for s in p.steps()]
    assert kinds == ["Checkout", *["ConsumerStep"] * 2, *["SmokeStep"] * 2]
    test = _steps(p, SmokeStep)[0]
    assert isinstance(test, SmokeStep) and test.here and dict(test.settings())[SmokeSetting.MACHINES] == HERE_ONLY


def test_the_mistakes_of_a_consumer() -> None:
    p, cs_cmake = _project()
    other, theirs = _project()
    fmt = p.repo("fmt", ref="main").build(CsCMake(RELEASE))
    folder = p.folder("sample")
    for bad in ("", "/sample", "../sample", "a\\b"):
        with pytest.raises(ProjectError, match="relative to it, with /, without .."):
            p.folder(bad)
    with pytest.raises(ProjectError, match=r"consumer 'a b': letters"):
        p.consumer("a b", folder=folder, checkouts=[])
    for taken in ("libs", "fmt"):
        with pytest.raises(ProjectError, match=f"the name of the consumer '{taken}' is taken"):
            p.consumer(taken, folder=folder, checkouts=[])
    with pytest.raises(ProjectError, match="of another project, libs"):
        p.consumer("s", folder=folder, checkouts=[theirs])
    with pytest.raises(ProjectError, match="of another project, libs"):
        p.consumer("s", folder=other.folder("sample"), checkouts=[cs_cmake])
    with pytest.raises(ProjectError, match=r"needs <workspace>/src/csCMake: the repository there is not one of its"):
        other.consumer("s", folder=other.folder("sample"), checkouts=[]).build(CsCMake(RELEASE))

    sample = p.consumer("s", folder=folder, checkouts=[cs_cmake])
    with pytest.raises(ProjectError, match="the repository 's' is declared twice"):
        p.repo("s", ref="main")
    with pytest.raises(ProjectError, match="s: a consumer not built"):
        p.steps()
    with pytest.raises(ProjectError, match="s: a consumer is built with CsCMake"):
        sample.build(Commands(lambda _: []))  # type: ignore[arg-type]
    with pytest.raises(ProjectError, match="s: no quality checks"):
        sample.build(CsCMake(RELEASE, checks=[Check.TIDY]))
    sample.build(CsCMake(DEBUG))
    with pytest.raises(ProjectError, match=r"s: build\(\) said twice"):
        sample.build(CsCMake(RELEASE))
    with pytest.raises(ProjectError, match="s: depends on csCMake, of another project"):
        sample.depends_on(theirs)
    with pytest.raises(ProjectError, match="'a b' is not a name of an apt package"):
        sample.system(apt=["a b"])
    with pytest.raises(ProjectError, match=r"system\(apt=\[...\]\)"):
        sample.system(apt="zlib1g-dev")
    sample.depends_on(fmt)
    with pytest.raises(ProjectError, match="s: depends on fmt, not published"):
        p.steps()


def test_software_is_not_on_a_clean_machine() -> None:
    p, cs_cmake = _project()
    cuda = SystemSoftware("CUDA", "12.8", linux=Scripts("true", "true"))
    fmt = p.repo("fmt", ref="main").build(CsCMake(RELEASE)).publish().system(software=[cuda])
    p.consumer("s", folder=fmt.folder("sample"), checkouts=[cs_cmake]).build(CsCMake(RELEASE)).depends_on(fmt)
    errors = make_plan(name_sources(p.steps(), "libs"), ALL).errors
    assert {d.code for d in errors} == {ConsumerStepCode.SOFTWARE}
    assert "s: it needs CUDA 12.8 (fmt), and a clean machine has no software" in errors[0].message
