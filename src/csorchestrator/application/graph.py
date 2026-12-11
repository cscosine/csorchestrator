"""The graph of a recipe: its layout in layers (what the shells draw and ``describe --graph`` prints), and a Mermaid
diagram of it (``describe --graph mermaid``: paste it in a Markdown file, GitHub draws it, or https://mermaid.live).

A step's layer is one below the deepest of the steps it needs (the first: the steps that need none); in a layer the
steps are ordered by where the steps they need are (fewer arrows crossing), else in the order they run.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import assert_never

from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Plan, Reused, Selected, Skipped, needed
from csorchestrator.domain.step import Step


@dataclass(frozen=True)
class Layout:
    """``layers``: the steps of each layer, from the first; ``needs``: the steps each one needs (its arrows)."""

    layers: tuple[tuple[StepKey, ...], ...]
    needs: Mapping[StepKey, tuple[StepKey, ...]]

    def place(self, key: StepKey) -> tuple[int, int]:
        """The layer of ``key`` and its position in it."""
        return next((i, layer.index(key)) for i, layer in enumerate(self.layers) if key in layer)


def layout(steps: Sequence[Step]) -> Layout:
    """``steps`` in the order they run (``plan.run_order``) laid out in layers."""
    keys = [s.key for s in steps]
    known = frozenset(keys)
    needs = {s.key: needed(s, known) for s in steps}
    depth: dict[StepKey, int] = {}
    for key in keys:  # in run order the steps a step needs come before it (a cycle, not run: the first layer)
        depth[key] = 1 + max((depth.get(n, -1) for n in needs[key]), default=-1)
    order = {key: i for i, key in enumerate(keys)}
    position: dict[StepKey, float] = {}
    layers: list[tuple[StepKey, ...]] = []
    for level in range(max(depth.values(), default=-1) + 1):
        members = [k for k in keys if depth[k] == level]

        def where(key: StepKey) -> tuple[float, int]:
            above = [position[n] for n in needs[key] if n in position]
            return (sum(above) / len(above) if above else float(order[key]), order[key])

        members.sort(key=where)
        position.update({key: float(i) for i, key in enumerate(members)})
        layers.append(tuple(members))
    return Layout(layers=tuple(layers), needs=needs)


def layer_lines(graph: Layout) -> list[str]:
    """The layout as text, a step per line under the number of its layer, with the steps it needs."""
    width = max((len(k.describe()) for layer in graph.layers for k in layer), default=0)
    lines: list[str] = []
    for number, layer in enumerate(graph.layers, start=1):
        for i, key in enumerate(layer):
            needs = graph.needs[key]
            text = key.describe().ljust(width) + ("  <- " + ", ".join(n.describe() for n in needs) if needs else "")
            lines.append(f"{str(number) if i == 0 else '':>3}  {text}".rstrip())
    return lines


_STYLES = (
    "classDef runs stroke-width:3px",
    "classDef skipped stroke-dasharray:4 4,color:#888",
    "classDef reused stroke-dasharray:1 3",
)


def mermaid(steps: Sequence[Step], plan: Plan | None = None) -> str:
    """``steps`` in the order they run; ``plan``: each node marked by its decision (a legend under the diagram)."""
    nodes = {step.key: f"s{i}" for i, step in enumerate(steps)}
    lines = ["flowchart TD"]
    for step in steps:
        label = step.key.describe() + (f"<br/><small>{step.title}</small>" if step.title else "")
        lines.append(f'    {nodes[step.key]}["{_quoted(label)}"]')
    for step in steps:
        lines += [f"    {nodes[need]} --> {nodes[step.key]}" for need in needed(step, nodes)]
    if plan is not None:
        lines += [f"    {style}" for style in _STYLES]
        for entry in plan.entries:
            match entry.decision:
                case Selected():
                    name = "runs"
                case Skipped():
                    name = "skipped"
                case Reused():
                    name = "reused"
                case _:  # pragma: no cover - mypy proves every decision is matched
                    assert_never(entry.decision)
            if entry.step.key in nodes:
                lines.append(f"    class {nodes[entry.step.key]} {name}")
    return "\n".join(lines) + "\n"


def _quoted(text: str) -> str:
    """Mermaid's escape of a double quote in a label."""
    return text.replace('"', "#quot;")
