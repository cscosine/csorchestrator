"""The graph of the repositories, drawn: the layers of the view-model's graph as columns from left to right, a box per
repository (its checkout and builds), an arrow from each to the ones that depend on it; the nodes every other one
depends on in a note above (``*``). The boxes are drawn again as the steps change; a click selects a box's steps."""

from collections.abc import Callable, Mapping

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QMouseEvent, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsPolygonItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QWidget,
)

from csorchestrator.application import presentation
from csorchestrator.application.graph import STANDALONE, Graph, common_line
from csorchestrator.application.presentation import Tone
from csorchestrator.application.view_model import ViewState
from csorchestrator.domain.key import StepKey

PAD, GAP_X, GAP_Y, ARROW = 8.0, 56.0, 12.0, 7.0
ARROW_ALPHA = 150  # of 255: an arrow not selected, lighter than the boxes' text
STANDALONE_COLUMNS = 4  # the standalone nodes' rows: at least this many boxes wide
NODE_DATA = 0  # QGraphicsItem.data: the node name of a box and of its texts


class GraphView(QGraphicsView):
    """``select``: called with the name of the node clicked."""

    def __init__(
        self,
        graph: Graph,
        colours: Mapping[Tone, QColor | None],
        select: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("graph")
        self.setToolTip(presentation.GRAPH_TIP)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setScene(QGraphicsScene(self))
        self._colours, self._select = colours, select
        self._font = QFont(self.font())
        self._bold = QFont(self._font)
        self._bold.setBold(True)
        self._boxes: dict[str, QGraphicsRectItem] = {}
        self._names: dict[str, QGraphicsSimpleTextItem] = {}
        self._statuses: dict[str, QGraphicsSimpleTextItem] = {}
        self._arrows: dict[tuple[str, str], tuple[QGraphicsLineItem, QGraphicsPolygonItem]] = {}  # (from, to)
        self._selected: tuple[StepKey, ...] = ()
        self.graph = graph
        self.lay_out(graph)

    @property
    def boxes(self) -> Mapping[str, QGraphicsRectItem]:
        return self._boxes

    def lay_out(self, graph: Graph) -> None:
        """The scene built anew for ``graph``: the note of the common nodes, the layers as columns, the standalone
        nodes in rows under them."""
        self.graph = graph
        scene = self.scene()
        scene.clear()
        self._boxes.clear()
        self._names.clear()
        self._statuses.clear()
        self._arrows.clear()
        bold, plain = QFontMetricsF(self._bold), QFontMetricsF(self._font)
        names = [f"{name} {presentation.CHANGED_MARK}" for name in graph.nodes]
        sample = plain.horizontalAdvance(presentation.GRAPH_STATUS_SAMPLE)
        width = max([sample, *(bold.horizontalAdvance(n) for n in names)]) + 2 * PAD
        height = bold.height() + plain.height() + 2 * PAD
        top = 0.0
        if graph.common:
            self._note(common_line(graph), top)
            top += plain.height() + GAP_Y
        tallest = max((len(layer) for layer in graph.layers), default=0)
        for column, layer in enumerate(graph.layers):
            first = top + (tallest - len(layer)) * (height + GAP_Y) / 2  # each layer centred
            for row, name in enumerate(layer):
                self._box(name, QRectF(column * (width + GAP_X), first + row * (height + GAP_Y), width, height))
        for name, needs in graph.needs.items():
            for need in needs:
                out, into = graph.needed_by(need), graph.needs[name]  # where on the edges: one point per arrow
                tail = _along(self._boxes[need].rect(), out.index(name), len(out), right=True)
                head = _along(self._boxes[name].rect(), into.index(need), len(into), right=False)
                self._arrows[(need, name)] = self._arrow(tail, head)
        if graph.standalone:
            top += tallest * (height + GAP_Y) + (GAP_Y if tallest else 0)
            self._note(f"{STANDALONE}:", top)
            top += plain.height() + GAP_Y
            columns = max(len(graph.layers), STANDALONE_COLUMNS)
            for i, name in enumerate(graph.standalone):
                row, column = divmod(i, columns)
                self._box(name, QRectF(column * (width + GAP_X), top + row * (height + GAP_Y), width, height))
        scene.setSceneRect(scene.itemsBoundingRect())

    def _note(self, text: str, top: float) -> None:
        note = self.scene().addSimpleText(text, self._font)
        note.setBrush(self.palette().text())
        note.setPos(0.0, top)

    def _box(self, name: str, rect: QRectF) -> None:
        """A node's box: its name, its status line (drawn by ``draw``); its tooltip names its dependencies."""
        box = self.scene().addRect(rect)
        box.setData(NODE_DATA, name)
        box.setBrush(QBrush(self.palette().base()))
        box.setToolTip(presentation.node_tip(self.graph, name))
        title = QGraphicsSimpleTextItem(box)
        title.setFont(self._bold)
        title.setPos(rect.topLeft() + QPointF(PAD, PAD))
        status = QGraphicsSimpleTextItem(box)
        status.setFont(self._font)
        status.setPos(rect.topLeft() + QPointF(PAD, PAD + QFontMetricsF(self._bold).height()))
        for item in (title, status):
            item.setData(NODE_DATA, name)
            item.setToolTip(box.toolTip())
        self._boxes[name], self._names[name], self._statuses[name] = box, title, status

    def _arrow(self, tail: QPointF, head: QPointF) -> tuple[QGraphicsLineItem, QGraphicsPolygonItem]:
        """From the right of the node depended on to the left of the node depending on it."""
        pen = self._arrow_pen(bold=False)
        line = self.scene().addLine(tail.x(), tail.y(), head.x(), head.y(), pen)
        line.setZValue(-1)
        direction = head - tail
        length = max((direction.x() ** 2 + direction.y() ** 2) ** 0.5, 1.0)
        unit = direction / length
        normal = QPointF(-unit.y(), unit.x())
        tip = QPolygonF([head, head - unit * ARROW * 1.6 + normal * ARROW, head - unit * ARROW * 1.6 - normal * ARROW])
        arrowhead = QGraphicsPolygonItem(tip)
        arrowhead.setPen(pen)
        arrowhead.setBrush(QBrush(pen.color()))
        self.scene().addItem(arrowhead)
        return line, arrowhead

    def _arrow_pen(self, *, bold: bool) -> QPen:
        """The text's colour (seen on any theme), lighter for the arrows not selected."""
        colour = QColor(self.palette().text().color())
        colour.setAlpha(255 if bold else ARROW_ALPHA)
        return QPen(colour, 2.4 if bold else 1.4)

    def draw(self, state: ViewState) -> None:
        """Every box as its steps are now: the name, how many run and in each status, the colour that sums them up."""
        for name, node in self.graph.nodes.items():
            rows = presentation.node_rows(state, node)
            title, status = presentation.graph_box(node, rows)
            self._names[name].setText(title)
            self._statuses[name].setText(status)
            colour = self._colours[presentation.node_tone(rows)]
            text = QBrush(colour) if colour is not None else self.palette().text()
            self._names[name].setBrush(text)
            self._statuses[name].setBrush(text)
            self._outline(name, colour)

    def show_selection(self, keys: tuple[StepKey, ...]) -> None:
        """The boxes of the selected steps outlined thick; the first kept in view."""
        self._selected = keys
        for name in self._boxes:
            self._outline(name, self._names[name].brush().color())
        chosen = {n for n in self._boxes if any(k in keys for k in self.graph.nodes[n].keys)}
        for (need, name), (line, head) in self._arrows.items():  # the arrows in and out of the selection: bold
            on = need in chosen or name in chosen
            pen = self._arrow_pen(bold=on)
            line.setPen(pen)
            line.setZValue(0 if on else -1)
            head.setPen(pen)
            head.setBrush(QBrush(pen.color()))
        first = next((self.graph.node_of(k) for k in keys if self.graph.node_of(k) in self._boxes), None)
        if first is not None:
            self.ensureVisible(self._boxes[first])

    def _outline(self, name: str, colour: QColor | None) -> None:
        width = 3.0 if any(k in self._selected for k in self.graph.nodes[name].keys) else 1.0
        self._boxes[name].setPen(QPen(colour if colour is not None else self.palette().text().color(), width))

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt's name
        item: QGraphicsItem | None = self.itemAt(event.position().toPoint())
        name = item.data(NODE_DATA) if item is not None else None
        if isinstance(name, str) and event.button() == Qt.MouseButton.LeftButton:
            self._select(name)
            return
        super().mousePressEvent(event)


def _along(rect: QRectF, index: int, count: int, *, right: bool) -> QPointF:
    """The ``index``-th of ``count`` points spread on a box's right (or left) edge: arrows apart, never one on
    another."""
    return QPointF(rect.right() if right else rect.left(), rect.top() + rect.height() * (index + 1) / (count + 1))
