"""The desktop UI (PySide6): a thin shell drawing the view-model. ``csorchestrator --recipe <script> gui``.

Left the step tree (step, status, time), right the selected step's details, its retry and extras, and its live log;
on top the profile, run, stop and the history clean. The view-model wakes the window from the run's worker through a
queued signal; the window takes the changes on the GUI thread and redraws what changed.
"""

import sys
from collections.abc import Callable, Sequence
from typing import assert_never

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QBrush, QCloseEvent, QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from csorchestrator.application import presentation
from csorchestrator.application.presentation import Tone
from csorchestrator.application.session import Session
from csorchestrator.application.view_model import (
    LOG_LINES,
    Changes,
    Confirm,
    Done,
    LogLine,
    Refused,
    Request,
    RunViewModel,
    Started,
    StepRow,
)
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.profile import ALL
from csorchestrator.foundation.stream import Stream

COLOURS = {
    Tone.NEUTRAL: None,
    Tone.ACTIVE: QColor("#1f77b4"),
    Tone.GOOD: QColor("#2e8b57"),
    Tone.BAD: QColor("#c0392b"),
    Tone.MUTED: QColor("#888888"),
}
KEY_ROLE = Qt.ItemDataRole.UserRole


class _Bridge(QObject):
    """Carries the view-model's wake-up to the GUI thread (a queued connection, whatever thread emits)."""

    changed = Signal()


class MainWindow(QMainWindow):
    def __init__(self, session: Session) -> None:
        super().__init__()
        self.session = session
        self._bridge = _Bridge()
        self._bridge.changed.connect(self._take, Qt.ConnectionType.QueuedConnection)
        self.vm = RunViewModel(session, wake=self._bridge.changed.emit)
        self.selected: StepKey | None = None
        self._items: dict[StepKey, QTreeWidgetItem] = {}
        self._variants: set[StepKey] = set()
        self.setWindowTitle(f"csorchestrator: {session.recipe.name}")
        self.resize(1200, 750)
        self._build()
        self._show(self.vm.preview(ALL.name))
        self._draw_all()

    # --- layout ---

    def _build(self) -> None:
        bar = QToolBar("run")
        bar.setMovable(False)
        self.addToolBar(bar)
        self.profile = QComboBox()
        for available in self.vm.state().profiles:
            self.profile.addItem(available.profile.name)
            self.profile.setItemData(
                self.profile.count() - 1, available.profile.description, Qt.ItemDataRole.ToolTipRole
            )
        self.profile.currentTextChanged.connect(self._profile_changed)
        bar.addWidget(QLabel(" profile "))
        bar.addWidget(self.profile)
        self.run_button = QPushButton("Run")
        self.stop_button = QPushButton("Stop")
        self.clean_button = QPushButton("Clean history")
        for button, slot in (
            (self.run_button, self._run),
            (self.stop_button, self.vm.stop),
            (self.clean_button, self._clean),
        ):
            button.clicked.connect(slot)
            bar.addWidget(button)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["step", "status", "time"])
        self.tree.setColumnWidth(0, 260)
        self.tree.currentItemChanged.connect(self._selection_changed)
        for node in self.vm.state().tree:
            if len(node.keys) == 1:
                self._items[node.keys[0]] = self._item(self.tree.invisibleRootItem(), node.keys[0])
                continue
            parent = QTreeWidgetItem(self.tree.invisibleRootItem(), [node.step_id])
            parent.setExpanded(True)
            for key in node.keys:
                self._items[key] = self._item(parent, key)
                self._variants.add(key)

        self.details = QLabel("select a step")
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.action_row = QHBoxLayout()
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(LOG_LINES)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log.setFont(QFont("monospace"))
        side = QWidget()
        column = QVBoxLayout(side)
        column.addWidget(self.details)
        column.addLayout(self.action_row)
        column.addWidget(self.log, stretch=1)

        splitter = QSplitter()
        splitter.addWidget(self.tree)
        splitter.addWidget(side)
        splitter.setSizes([450, 750])
        self.setCentralWidget(splitter)
        self.run_line = QLabel()
        self.statusBar().addPermanentWidget(self.run_line, 1)  # beside the messages, never hidden by them

    def _item(self, parent: QTreeWidgetItem, key: StepKey) -> QTreeWidgetItem:
        item = QTreeWidgetItem(parent)
        item.setData(0, KEY_ROLE, key)
        return item

    # --- the view-model ---

    def _take(self) -> None:
        self._draw(self.vm.take_changes())

    def _draw(self, changes: Changes) -> None:
        if changes.everything:  # the whole log is drawn from the view-model: the new lines are in it
            self._draw_all()
            return
        for key in changes.steps:
            self._draw_step(key)
        if changes.run:
            self._draw_run()
        if changes.run or self.selected in changes.steps:
            self._draw_details()
        if self.selected is not None:
            self._write_log(changes.lines.get(self.selected, ()))

    def _draw_all(self) -> None:
        for key in self._items:
            self._draw_step(key)
        self._draw_run()
        self._draw_details()
        self._draw_log()

    def _draw_step(self, key: StepKey) -> None:
        row = self.vm.state().row(key)
        item = self._items[key]
        mark = presentation.STATUS_MARKS[row.status] if row.status is not None else " "
        name = row.key.scope.describe() if key in self._variants else row.label
        item.setText(0, f"{presentation.decision_mark(row.decision)} {mark} {name}")
        item.setText(1, presentation.status_text(row))
        item.setText(2, presentation.duration(row.duration_s))
        item.setToolTip(0, row.title or row.label)
        colour = COLOURS[presentation.tone(row)]
        for column in range(3):
            item.setForeground(column, QBrush(colour) if colour is not None else QBrush())

    def _draw_run(self) -> None:
        run = self.vm.state().run
        self.run_line.setText(presentation.run_line(run))
        colour = COLOURS[presentation.PHASE_TONES[run.phase]]
        self.run_line.setStyleSheet(f"color: {colour.name()}" if colour is not None else "")
        problems = presentation.diagnostic_lines((*run.diagnostics, *run.notices))
        self.run_line.setToolTip("\n".join(problems))
        self.run_button.setEnabled(not run.phase.active)
        self.stop_button.setEnabled(run.phase.active)
        self.clean_button.setEnabled(not run.phase.active)
        self.profile.setEnabled(not run.phase.active)

    def _draw_details(self) -> None:
        while (item := self.action_row.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:  # detached at once: only the buttons of the selected step are left
                widget.setParent(None)
                widget.deleteLater()
        if self.selected is None:
            self.details.setText("select a step")
            return
        row = self.vm.state().row(self.selected)
        self.details.setText("\n".join(presentation.step_details(row)))
        self._add_action("Retry", "run the step again, its default action", lambda: self._retry(row))
        for action in row.extras:
            self._add_action(presentation.action_label(action), action.description, self._extra_slot(action.name))
        self.action_row.addStretch(1)

    def _add_action(self, label: str, tooltip: str, slot: Callable[[], None]) -> None:
        button = QPushButton(label)
        button.setToolTip(tooltip)
        button.setEnabled(not self.vm.running)
        button.clicked.connect(slot)
        self.action_row.addWidget(button)

    def _draw_log(self) -> None:
        self.log.clear()
        if self.selected is not None:
            self._write_log(self.vm.log(self.selected))

    def _write_log(self, lines: Sequence[LogLine]) -> None:
        if not lines:
            return
        cursor = self.log.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        error, plain = QTextCharFormat(), QTextCharFormat()
        error.setForeground(QBrush(QColor("#c0392b")))
        for line in lines:
            if not self.log.document().isEmpty():
                cursor.insertBlock()
            cursor.insertText(line.text, error if line.stream is Stream.STDERR else plain)
        self.log.setTextCursor(cursor)
        self.log.ensureCursorVisible()  # follows the output down, but stays at the start of the lines
        self.log.horizontalScrollBar().setValue(0)

    def _show(self, request: Request) -> None:
        match request:
            case Started():
                pass
            case Done(message=message):
                self.statusBar().showMessage(message, 5000)
            case Refused(diagnostics=diagnostics):
                QMessageBox.warning(self, "csorchestrator", "\n".join(presentation.diagnostic_lines(diagnostics)))
            case Confirm(question=question, go=go):
                answer = QMessageBox.question(
                    self, "csorchestrator", question, defaultButton=QMessageBox.StandardButton.No
                )
                if answer == QMessageBox.StandardButton.Yes:
                    self._show(go())
            case _:  # pragma: no cover - mypy proves every request is matched
                assert_never(request)

    # --- the user ---

    def _profile_changed(self, name: str) -> None:
        if name and not self.vm.running:
            self._show(self.vm.preview(name))

    def _selection_changed(self, item: QTreeWidgetItem | None) -> None:
        key = item.data(0, KEY_ROLE) if item is not None else None
        if isinstance(key, StepKey) and key != self.selected:
            self.selected = key
            self._draw_details()
            self._draw_log()

    def _run(self) -> None:
        self._show(self.vm.run(self.profile.currentText()))

    def _retry(self, row: StepRow) -> None:
        self._show(self.vm.retry(row.key))

    def _extra_slot(self, action: str) -> Callable[[], None]:
        return lambda: self._extra(action)

    def _extra(self, action: str) -> None:
        if self.selected is not None:
            self._show(self.vm.extra(self.selected, action))

    def _clean(self) -> None:
        self._show(self.vm.clean_history())

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt's name
        """A run going on is stopped first: no process is left behind."""
        self.vm.stop()
        self.vm.wait(10)
        event.accept()


def run_gui(session: Session) -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    window = MainWindow(session)
    window.show()
    return app.exec()
