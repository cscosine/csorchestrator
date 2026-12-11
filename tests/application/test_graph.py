"""The graph of the repositories (what the shells draw, what ``describe --graph`` prints) and its lines."""

from pathlib import Path, PurePosixPath

from csorchestrator.api.project import Project
from csorchestrator.application import presentation
from csorchestrator.application.graph import dependency_graph, layer_lines, mermaid
from csorchestrator.application.view_model import RunViewModel
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.cscmake_build import FromCheckout
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import make_plan, run_order
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Step
from csorchestrator.toolbox import cscmake
from tests.application.shells import NINJA, smoke_session


def test_each_node_one_layer_below_the_deepest_it_depends_on() -> None:
    steps = [
        Step(id="a"),
        Step(id="b"),
        Step(id="c", needs=("b",)),
        Step(id="d", needs=("a",)),
        Step(id="e", needs=("a", "d")),
    ]
    graph = dependency_graph(steps)
    assert graph.layers == (("a", "b"), ("d", "c"), ("e",))  # d under a, c under b: no crossing
    assert graph.needs["e"] == ("d",)  # a: implied by d
    assert layer_lines(graph) == ["  1  a", "     b", "  2  d  <- a", "     c  <- b", "  3  e  <- d"]


def test_a_cycle_is_laid_out_without_failing() -> None:
    """The plan reports the cycle; the shells still draw the recipe."""
    graph = dependency_graph([Step(id="a", needs=("b",)), Step(id="b", needs=("a",))])
    assert sorted(n for layer in graph.layers for n in layer) == ["a", "b"]


def _repo(name: str) -> Checkout:
    return Checkout(id=name, url=f"git@github.com:cscosine/{name}.git", ref="main", folder=PurePosixPath(f"src/{name}"))


class _Build(Step):
    """A build of the checkout its id names."""

    def built_from(self) -> str | None:
        return self.id.removeprefix("build/")


def _builds(name: str, *depends: str) -> list[Step]:
    needs = (name, "tool", *(f"build/{d}" for d in depends))
    return [_Build(id=f"build/{name}", scope=PerVariant(Variant(v)), needs=needs) for v in ("gcc", "clang")]


def test_a_repository_is_its_checkout_and_its_builds() -> None:
    """A node per repository (its builds, every variant, in it); the one every other needs aside (``*``); those with
    no dependency left out on request."""
    builds = [*_builds("fmt"), *_builds("spdlog", "fmt"), *_builds("zstd")]
    steps = [_repo("tool"), _repo("fmt"), _repo("spdlog"), _repo("zstd"), *builds]
    graph = dependency_graph(run_order(steps).value or ())
    assert graph.common == ("tool",) and graph.layers == (("fmt",), ("spdlog",)) and graph.standalone == ("zstd",)
    assert graph.needs == {"fmt": (), "zstd": (), "spdlog": ("fmt",)} and graph.needed_by("fmt") == ("spdlog",)
    assert layer_lines(graph)[-1] == "no dependency either way: zstd"
    assert presentation.node_tip(graph, "fmt") == "fmt\ndepends on: —; and on * (tool)\nneeded by: spdlog"
    assert len(graph.nodes["spdlog"].keys) == 3  # its checkout, its build in two variants
    assert graph.node_of(StepKey("build/fmt", PerVariant(Variant("clang")))) == "fmt"
    assert layer_lines(graph)[0] == "* = tool: every other one depends on it"
    only = dependency_graph(run_order(steps).value or (), dependencies_only=True)
    assert only.layers == (("fmt",), ("spdlog",)) and only.common == ("tool",) and "zstd" not in only.nodes
    plan = make_plan(steps, ALL).value
    assert plan is not None
    text = mermaid(only, plan)
    assert 'common["* = tool: every other one depends on it"]' in text and "    n0 --> n1\n" in text
    assert '    n1["spdlog<br/><small>3 steps</small>"]' in text and "    class n1 runs\n" in text


def test_a_csCMake_build_is_drawn_in_its_checkout() -> None:  # noqa: N802 - csCMake's name
    fmt = _repo("fmt")
    build = cscmake.build(id="build/fmt", source=FromCheckout("fmt"), variant=NINJA, configurations=(cscmake.RELEASE,))
    assert build.built_from() == "fmt" and fmt.built_from() is None


def test_the_lines_of_the_graph_with_the_steps_status(tmp_path: Path) -> None:
    vm = RunViewModel(smoke_session(tmp_path))
    state = vm.state()
    assert state.graph == dependency_graph(run_order(vm._session.recipe.steps).value or ())
    lines = presentation.graph_lines(state)
    assert [line.layer for line in lines[:2]] == ["1", ""]
    build = next(line for line in lines if line.text.startswith("build "))
    assert build.layer == "2" and build.needs == "← shell" and build.text.strip() == "build  2 steps"
    assert len(build.keys) == 2  # debug, release
    vm.set_dependencies_only(True)
    assert "sleep" not in vm.state().graph.nodes and "build" in vm.state().graph.nodes


def test_a_package_is_drawn_in_its_repository_a_record_not_at_all() -> None:
    """A variant's record needs every package: drawn, it would be a node under every repository."""
    p = Project("libs", variants=(NINJA,), git="https://example.com/org", version="1.0.0")
    p.repo("csCMake", ref="v1", folder=cscmake.FOLDER)
    fmt = p.repo("fmt", ref="main").build(cscmake.CsCMake(cscmake.RELEASE)).publish()
    p.repo("spdlog", ref="main").build(cscmake.CsCMake(cscmake.RELEASE)).depends_on(fmt).publish()
    graph = dependency_graph(run_order(p.steps()).value or ())
    assert set(graph.nodes) == {"fmt", "spdlog"} and graph.common == ("csCMake",)
    assert StepKey("package/fmt", PerVariant(NINJA)) in graph.nodes["fmt"].keys
    assert graph.node_of(StepKey("release-manifest", PerVariant(NINJA))) is None
