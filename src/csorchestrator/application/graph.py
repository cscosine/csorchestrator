"""The graph of a recipe's dependencies: what the shells draw and ``describe --graph`` prints, and a Mermaid diagram of
it (``describe --graph mermaid``: paste it in a Markdown file, GitHub draws it, or https://mermaid.live).

A node is a repository: a checkout and the steps built from it (``Step.built_from``), in every variant; a step that is
neither is a node of its own. A node depends on another when one of its steps needs one of the other's. The nodes
every other one depends on (csCMake, in a project of csCMake builds) are drawn aside, as ``*``; a dependency implied
by another one (A needs B, B needs C: not A needs C) is not drawn. ``standalone``: the nodes left with no dependency,
either way; ``dependencies_only`` leaves them out.

A node's layer is one below the deepest of the nodes it depends on (the first: those that depend on none); in a layer
the nodes are ordered by where the nodes they depend on are (fewer arrows crossing), else in the order they run.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Plan, Reused, Selected, needed
from csorchestrator.domain.step import Step

COMMON_MARK = "*"


@dataclass(frozen=True)
class Node:
    """A repository (or a step alone), by its name: its steps, in the order they run."""

    name: str
    keys: tuple[StepKey, ...]


@dataclass(frozen=True)
class Graph:
    """``layers``: the names of the nodes with a dependency (either way) in each layer, from the first; ``needs``: the
    nodes each one depends on (its arrows); ``common``: the nodes every other one depends on (drawn aside, their
    arrows left out); ``standalone``: the nodes with no dependency either way, drawn apart (none with
    ``dependencies_only``)."""

    nodes: Mapping[str, Node]
    layers: tuple[tuple[str, ...], ...]
    needs: Mapping[str, tuple[str, ...]]
    common: tuple[str, ...] = ()
    standalone: tuple[str, ...] = ()

    def needed_by(self, name: str) -> tuple[str, ...]:
        """The nodes that depend on ``name`` (its arrows out)."""
        return tuple(n for n, needs in self.needs.items() if name in needs)

    def node_of(self, key: StepKey) -> str | None:
        """The node a step is drawn in (none: a common node's, or a standalone one left out)."""
        return next((n.name for n in self.nodes.values() if key in n.keys), None)


def dependency_graph(steps: Sequence[Step], *, dependencies_only: bool = False) -> Graph:
    """``steps`` in the order they run (``plan.run_order``) as their repositories' graph; the kinds not drawn
    (``Step.in_graph``) left out."""
    steps = [s for s in steps if s.in_graph]
    unit = {s.key: s.built_from() or s.id for s in steps}
    keys: dict[str, list[StepKey]] = {}
    for step in steps:
        keys.setdefault(unit[step.key], []).append(step.key)
    known = frozenset(unit)
    depends: dict[str, set[str]] = {name: set() for name in keys}
    for step in steps:
        for need in needed(step, known):
            if unit[need] != unit[step.key]:
                depends[unit[step.key]].add(unit[need])
    above = _ancestors(depends)
    common = _common(list(keys), above)
    rest = [n for n in keys if n not in common]
    reduced = {n: _reduced(depends[n] - set(common), above) for n in rest}
    needing = {d for n in rest for d in reduced[n]}
    standalone = [n for n in rest if not reduced[n] and n not in needing]
    linked = [n for n in rest if n not in standalone]
    shown = linked if dependencies_only else rest
    ordered = {n: tuple(sorted(reduced[n], key=list(keys).index)) for n in shown}
    return Graph(
        nodes={n: Node(n, tuple(keys[n])) for n in shown},
        layers=_layers(linked, ordered),
        needs=ordered,
        common=tuple(common),
        standalone=() if dependencies_only else tuple(standalone),
    )


def _ancestors(depends: Mapping[str, set[str]]) -> dict[str, frozenset[str]]:
    """Every node each one depends on, through others too (a cycle: its nodes depend on one another)."""
    found: dict[str, frozenset[str]] = {}
    for start in depends:
        seen: set[str] = set()
        todo = list(depends[start])
        while todo:
            name = todo.pop()
            if name not in seen:
                seen.add(name)
                todo += depends.get(name, ())
        found[start] = frozenset(seen - {start})
    return found


def _common(names: list[str], above: Mapping[str, frozenset[str]]) -> list[str]:
    """The nodes every other one depends on, as long as two others at least are left; in the order they run."""
    common: list[str] = []
    while True:
        rest = [n for n in names if n not in common]
        found = next((c for c in rest if len(rest) > 2 and all(c in above[n] for n in rest if n != c)), None)
        if found is None:
            return sorted(common, key=names.index)
        common.append(found)


def _reduced(depends: set[str], above: Mapping[str, frozenset[str]]) -> set[str]:
    """``depends`` without the nodes another of them depends on (their arrow is implied)."""
    return {d for d in depends if not any(d in above[other] for other in depends if other != d)}


def _layers(names: list[str], needs: Mapping[str, tuple[str, ...]]) -> tuple[tuple[str, ...], ...]:
    depth: dict[str, int] = {}

    def deepest(name: str, path: frozenset[str]) -> int:
        if name not in depth:
            below = [n for n in needs[name] if n in needs and n not in path]  # a cycle: cut where it closes
            depth[name] = 1 + max((deepest(n, path | {name}) for n in below), default=-1)
        return depth[name]

    for name in names:
        deepest(name, frozenset())
    order = {name: i for i, name in enumerate(names)}
    position: dict[str, float] = {}
    layers: list[tuple[str, ...]] = []
    for level in range(max(depth.values(), default=-1) + 1):
        members = [n for n in names if depth[n] == level]

        def where(name: str) -> tuple[float, int]:
            placed = [position[n] for n in needs[name] if n in position]
            return (sum(placed) / len(placed) if placed else float(order[name]), order[name])

        members.sort(key=where)
        position.update({name: float(i) for i, name in enumerate(members)})
        layers.append(tuple(members))
    return tuple(layers)


def common_line(graph: Graph) -> str:
    """The note of the common nodes (none: nothing): ``* = csCMake: every other one depends on it``."""
    if not graph.common:
        return ""
    names = ", ".join(graph.common)
    return f"{COMMON_MARK} = {names}: every other one depends on {'it' if len(graph.common) == 1 else 'them'}"


STANDALONE = "no dependency either way"


def layer_lines(graph: Graph) -> list[str]:
    """The graph as text, a node per line under the number of its layer, with the nodes it depends on; the common
    ones first, the standalone ones last."""
    width = max((len(name) for layer in graph.layers for name in layer), default=0)
    lines = [common_line(graph)] if graph.common else []
    for number, layer in enumerate(graph.layers, start=1):
        for i, name in enumerate(layer):
            needs = graph.needs[name]
            text = name.ljust(width) + ("  <- " + ", ".join(needs) if needs else "")
            lines.append(f"{str(number) if i == 0 else '':>3}  {text}".rstrip())
    if graph.standalone:
        lines.append(f"{STANDALONE}: " + ", ".join(graph.standalone))
    return lines


_STYLES = (
    "classDef runs stroke-width:3px",
    "classDef skipped stroke-dasharray:4 4,color:#888",
    "classDef reused stroke-dasharray:1 3",
)


def mermaid(graph: Graph, plan: Plan | None = None) -> str:
    """The graph as a Mermaid flowchart; ``plan``: each node marked by its steps' decisions (it runs when one of them
    does)."""
    ids = {name: f"n{i}" for i, name in enumerate([*(n for layer in graph.layers for n in layer), *graph.standalone])}
    lines = ["flowchart TD"]
    if graph.common:
        lines.append(f'    common["{_quoted(common_line(graph))}"]')
    for name, node_id in ids.items():
        steps = len(graph.nodes[name].keys)
        lines.append(f'    {node_id}["{_quoted(name)}<br/><small>{steps} step{"s" if steps != 1 else ""}</small>"]')
    for name, node_id in ids.items():
        lines += [f"    {ids[need]} --> {node_id}" for need in graph.needs[name]]
    if plan is not None:
        lines += [f"    {style}" for style in _STYLES]
        decisions = {e.step.key: e.decision for e in plan.entries}
        for name, node_id in ids.items():
            mine = [decisions[k] for k in graph.nodes[name].keys if k in decisions]
            mark = (
                "runs"
                if any(isinstance(d, Selected) for d in mine)
                else "reused"
                if any(isinstance(d, Reused) for d in mine)
                else "skipped"
            )
            lines.append(f"    class {node_id} {mark}")
    return "\n".join(lines) + "\n"


def _quoted(text: str) -> str:
    """Mermaid's escape of a double quote in a label."""
    return text.replace('"', "#quot;")
