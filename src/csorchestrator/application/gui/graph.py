"""The graph of the steps, drawn: the layers of the view-model's layout as columns from left to right, a box per step,
an arrow from each step to the steps that need it. The boxes are drawn again as the steps change; a click selects a
step (as in the tree)."""

from collections.abc import Callable, Mapping

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QMouseEvent, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsPolygonItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QWidget,
)

from csorchestrator.application import presentation
from csorchestrator.application.graph import Layout
from csorchestrator.application.presentation import Tone
from csorchestrator.application.view_model import StepRow
from csorchestrator.domain.key import StepKey

PAD, GAP_X, GAP_Y, ARROW = 8.0, 56.0, 12.0, 7.0
KEY_DATA = 0  # QGraphicsItem.data: the step key of a box and of its texts
STATUS_SAMPLE = "interrupted  999.9s"  # the widest status line a box makes room for


class GraphView(QGraphicsView):
    """``select``: called with the key of the box clicked."""

    def __init__(
        self,
        graph: Layout,
        colours: Mapping[Tone, QColor | None],
        select: Callable[[StepKey], None],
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
        self._boxes: dict[StepKey, QGraphicsRectItem] = {}
        self._names: dict[StepKey, QGraphicsSimpleTextItem] = {}
        self._statuses: dict[StepKey, QGraphicsSimpleTextItem] = {}
        self._selected: tuple[StepKey, ...] = ()
        self._lay_out(graph)

    @property
    def boxes(self) -> Mapping[StepKey, QGraphicsRectItem]:
        return self._boxes

    def _lay_out(self, graph: Layout) -> None:
        bold, plain = QFontMetricsF(self._bold), QFontMetricsF(self._font)
        names = [f"+ ✔ {key.describe()} {presentation.CHANGED_MARK}" for layer in graph.layers for key in layer]
        width = max([plain.horizontalAdvance(STATUS_SAMPLE), *(bold.horizontalAdvance(n) for n in names)]) + 2 * PAD
        height = bold.height() + plain.height() + 2 * PAD
        tallest = max((len(layer) for layer in graph.layers), default=0)
        scene = self.scene()
        for column, layer in enumerate(graph.layers):
            top = (tallest - len(layer)) * (height + GAP_Y) / 2  # each layer centred
            for row, key in enumerate(layer):
                box = scene.addRect(QRectF(column * (width + GAP_X), top + row * (height + GAP_Y), width, height))
                box.setData(KEY_DATA, key)
                box.setBrush(QBrush(self.palette().base()))
                name = QGraphicsSimpleTextItem(box)
                name.setFont(self._bold)
                name.setPos(box.rect().topLeft() + QPointF(PAD, PAD))
                status = QGraphicsSimpleTextItem(box)
                status.setFont(self._font)
                status.setPos(box.rect().topLeft() + QPointF(PAD, PAD + bold.height()))
                for item in (name, status):
                    item.setData(KEY_DATA, key)
                self._boxes[key], self._names[key], self._statuses[key] = box, name, status
        for key, needs in graph.needs.items():
            for need in needs:
                self._arrow(self._boxes[need].rect(), self._boxes[key].rect())

    def _arrow(self, start: QRectF, end: QRectF) -> None:
        """From the right of ``start`` (the step needed) to the left of ``end`` (the step needing it)."""
        tail = QPointF(start.right(), start.center().y())
        head = QPointF(end.left(), end.center().y())
        pen = QPen(self.palette().mid().color(), 1.2)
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

    def draw_step(self, row: StepRow) -> None:
        """A step's box as it is now: its marks and name, its status and time, the colour of its status."""
        name, status = presentation.graph_box(row)
        self._names[row.key].setText(name)
        self._statuses[row.key].setText(status)
        colour = self._colours[presentation.tone(row)]
        text = QBrush(colour) if colour is not None else self.palette().text()
        self._names[row.key].setBrush(text)
        self._statuses[row.key].setBrush(text)
        self._outline(row.key, colour)

    def show_selection(self, keys: tuple[StepKey, ...]) -> None:
        """The selected steps outlined thick; the first kept in view."""
        before, self._selected = self._selected, keys
        for key in (*before, *keys):
            if key in self._boxes:
                self._outline(key, self._names[key].brush().color())
        if keys and keys[0] in self._boxes:
            self.ensureVisible(self._boxes[keys[0]])

    def _outline(self, key: StepKey, colour: QColor | None) -> None:
        width = 3.0 if key in self._selected else 1.0
        self._boxes[key].setPen(QPen(colour if colour is not None else self.palette().text().color(), width))

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt's name
        item: QGraphicsItem | None = self.itemAt(event.position().toPoint())
        key = item.data(KEY_DATA) if item is not None else None
        if isinstance(key, StepKey) and event.button() == Qt.MouseButton.LeftButton:
            self._select(key)
            return
        super().mousePressEvent(event)
