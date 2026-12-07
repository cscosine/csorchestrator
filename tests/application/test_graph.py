"""The layout of the graph (what the shells draw, what ``describe --graph`` prints) and its lines."""

from pathlib import Path

from csorchestrator.application import presentation
from csorchestrator.application.graph import layer_lines, layout
from csorchestrator.application.view_model import RunViewModel
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import run_order
from csorchestrator.domain.step import Step
from tests.application.shells import smoke_session


def _keys(*ids: str) -> tuple[StepKey, ...]:
    return tuple(StepKey(i) for i in ids)


def test_each_step_one_layer_below_the_deepest_it_needs() -> None:
    steps = [
        Step(id="a"),
        Step(id="b"),
        Step(id="c", needs=("b",)),
        Step(id="d", needs=("a",)),
        Step(id="e", needs=("a", "d")),
    ]
    graph = layout(steps)
    assert graph.layers == (_keys("a", "b"), _keys("d", "c"), _keys("e"))  # d under a, c under b: no crossing
    assert graph.needs[StepKey("e")] == _keys("a", "d") and graph.place(StepKey("c")) == (1, 1)
    assert layer_lines(graph) == ["  1  a", "     b", "  2  d  <- a", "     c  <- b", "  3  e  <- a, d"]


def test_a_cycle_is_laid_out_without_failing() -> None:
    """The plan reports the cycle; the shells still draw the recipe."""
    graph = layout([Step(id="a", needs=("b",)), Step(id="b", needs=("a",))])
    assert sorted(k.id for layer in graph.layers for k in layer) == ["a", "b"]


def test_the_lines_of_the_graph_with_the_steps_status(tmp_path: Path) -> None:
    vm = RunViewModel(smoke_session(tmp_path))
    state = vm.state()
    assert state.graph == layout(run_order(vm._session.recipe.steps).value or ())
    lines = presentation.graph_lines(state)
    assert [line.layer for line in lines[:2]] == ["1", ""]
    debug = next(line for line in lines if line.key.describe() == "build [debug]")
    assert debug.layer == "2" and debug.needs == "← shell" and debug.text.strip() == "build [debug]"
    assert presentation.graph_box(state.row(debug.key)) == ("    build [debug]", "")
