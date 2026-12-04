"""The desktop UI (PySide6): a thin shell drawing the view-model. ``csorchestrator --recipe <script> gui``.

Left the step tree (step, status, time; groups of consecutive steps, step ids with their variants), right the
selection (a step, a step id with all its variants, a group): its details, retry and extras, the mode of its
checkouts, and its live log. On top the profile, run, stop, the Clean menu (the run history, the checkouts, the
workspace), and the run shown: the live one or a past one (read only). During a run the selection follows the
running step, until the user selects one.

The view-model wakes the window from the run's worker through a queued signal; the window takes the changes on the
GUI thread and redraws what changed.
"""

import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import assert_never

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QAction, QBrush, QCloseEvent, QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QCompleter,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QToolBar,
    QToolButton,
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
    GroupNode,
    LogLine,
    Refused,
    Request,
    RunViewModel,
    Started,
    StepRow,
    StepStatus,
    TreeNode,
)
from csorchestrator.domain.checkout import CheckoutMode
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.profile import ALL
from csorchestrator.engine.clean import Area
from csorchestrator.foundation.stream import Stream

COLOURS = {
    Tone.NEUTRAL: None,
    Tone.ACTIVE: QColor("#1f77b4"),
    Tone.GOOD: QColor("#2e8b57"),
    Tone.BAD: QColor("#c0392b"),
    Tone.MUTED: QColor("#888888"),
}
KEY_ROLE = Qt.ItemDataRole.UserRole  # the step keys of a tree item: one step, or every variant of a step id

Keys = tuple[StepKey, ...]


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
        self.selected: Keys = ()
        self.follow = True  # the selection follows the running step, until the user selects one
        self._items: dict[StepKey, QTreeWidgetItem] = {}
        self._variants: set[StepKey] = set()
        self._groups: dict[StepKey, tuple[QTreeWidgetItem, GroupNode]] = {}  # each step of a group: its group's item
        self._runs_shown: tuple[str, ...] = ()
        self.setWindowTitle(f"csorchestrator: {session.recipe.name}")
        self.resize(1200, 750)
        self._build()
        self._show(self.vm.preview(ALL.name))
        first = next(iter(self._items), None)
        if first is not None:  # the first step is the selection from the start
            self._select(first)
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
        self.save_button = QPushButton("Save…")
        self.save_button.setToolTip("save the profile with the choices made here, as a new profile")
        self.save_button.clicked.connect(self._save)
        bar.addWidget(self.save_button)
        self.run_button = QPushButton("Run")
        self.stop_button = QPushButton("Stop")
        for button, slot in ((self.run_button, self._run), (self.stop_button, self.vm.stop)):
            button.clicked.connect(slot)
            bar.addWidget(button)
        self.clean_button = QToolButton()
        self.clean_button.setText("Clean")
        self.clean_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.clean_button)
        self.clean_actions: dict[str, QAction] = {}
        for value, label, area in presentation.CLEAN_CHOICES:
            action = menu.addAction(label)
            action.triggered.connect(lambda _=False, area=area: self._clean(area))
            self.clean_actions[value] = action
        self.clean_button.setMenu(menu)
        bar.addWidget(self.clean_button)
        self.follow_button = QPushButton("Follow")
        self.follow_button.setCheckable(True)
        self.follow_button.setChecked(True)
        self.follow_button.setToolTip("the selection follows the running step")
        self.follow_button.toggled.connect(self._follow_toggled)
        bar.addWidget(self.follow_button)
        self.shown = QComboBox()
        self.shown.setMinimumContentsLength(40)
        self.shown.addItem("live run", None)
        self.shown.currentIndexChanged.connect(self._shown_changed)
        bar.addWidget(QLabel("  show "))
        bar.addWidget(self.shown)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["step", "status", "time"])
        self.tree.setColumnWidth(0, 260)
        self.tree.currentItemChanged.connect(self._selection_changed)
        root = self.tree.invisibleRootItem()
        for tree_item in self.vm.state().tree:
            match tree_item:
                case GroupNode():
                    parent = QTreeWidgetItem(root, [tree_item.group])
                    parent.setData(0, KEY_ROLE, tree_item.keys)
                    parent.setExpanded(True)
                    bold = parent.font(0)
                    bold.setBold(True)
                    parent.setFont(0, bold)
                    for node in tree_item.nodes:
                        self._add_node(parent, node)
                    for key in tree_item.keys:
                        self._groups[key] = (parent, tree_item)
                case TreeNode():
                    self._add_node(root, tree_item)
                case _:  # pragma: no cover - mypy proves every item is matched
                    assert_never(tree_item)

        self.details = QLabel("select a step")
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.action_row = QHBoxLayout()
        self._build_choices()
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(LOG_LINES)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log.setFont(QFont("monospace"))
        side = QWidget()
        column = QVBoxLayout(side)
        column.addWidget(self.details)
        column.addLayout(self.action_row)
        column.addWidget(self.choices)
        column.addWidget(self.log, stretch=1)

        splitter = QSplitter()
        splitter.addWidget(self.tree)
        splitter.addWidget(side)
        splitter.setSizes([450, 750])
        self.setCentralWidget(splitter)
        self.run_line = QLabel()
        self.statusBar().addPermanentWidget(self.run_line, 1)  # beside the messages, never hidden by them

    def _add_node(self, parent: QTreeWidgetItem, node: TreeNode) -> None:
        """A step id: an item, or its variants under it."""
        if len(node.keys) == 1:
            self._items[node.keys[0]] = self._item(parent, node.keys[0])
            return
        variants = QTreeWidgetItem(parent, [node.step_id])
        variants.setData(0, KEY_ROLE, node.keys)
        variants.setExpanded(True)
        for key in node.keys:
            self._items[key] = self._item(variants, key)
            self._variants.add(key)

    def _build_choices(self) -> None:
        """The choices of the selected checkouts (mode, depth, ref; one's own checkout for a single one): built once,
        shown for checkouts only; the text fields are filled when the selection changes, never while typed in."""
        self.choices = QWidget()
        row = QHBoxLayout(self.choices)
        row.setContentsMargins(0, 0, 0, 0)
        self.step_mode = self._mode_box(presentation.STEP_MODES, None)
        self.step_mode.setObjectName("step-mode")
        self.step_mode.setToolTip("the mode of the selected checkouts in the next runs, over every other choice")
        self.step_mode.currentIndexChanged.connect(lambda i: self._step_mode_changed(self.step_mode.itemData(i)))
        self.step_depth = QComboBox()
        self.step_depth.setObjectName("step-depth")
        for label, depth in presentation.STEP_DEPTHS:
            self.step_depth.addItem(label, depth)
        self.step_depth.setToolTip("the commits fetched for the selected checkouts, over every other choice")
        self.step_depth.currentIndexChanged.connect(lambda i: self._step_depth_changed(self.step_depth.itemData(i)))
        self.step_ref = QLineEdit()
        self.step_ref.setObjectName("step-ref")
        self.step_ref.setPlaceholderText("ref: as set (a branch, tag or commit; Enter)")
        self.step_ref.returnPressed.connect(self._step_ref_entered)
        self.step_path = QLineEdit()
        self.step_path.setObjectName("step-path")
        self.step_path.setPlaceholderText("your own checkout: its folder (Enter)")
        self.step_path.returnPressed.connect(self._step_path_entered)
        self.step_path_button = QPushButton("Folder…")
        self.step_path_button.setToolTip("choose the folder of your own checkout of it, used as it is")
        self.step_path_button.clicked.connect(self._choose_path)
        for widget in (self.step_mode, self.step_depth, self.step_ref, self.step_path, self.step_path_button):
            row.addWidget(widget)
        self.choices.hide()
        self._choices_for: tuple[StepKey, ...] | None = None

    def _mode_box(
        self, choices: tuple[tuple[str, CheckoutMode | None], ...], current: CheckoutMode | None
    ) -> QComboBox:
        box = QComboBox()
        for label, mode in choices:
            box.addItem(label, mode)
        box.setCurrentIndex(max(box.findData(current), 0))
        return box

    def _item(self, parent: QTreeWidgetItem, key: StepKey) -> QTreeWidgetItem:
        item = QTreeWidgetItem(parent)
        item.setData(0, KEY_ROLE, (key,))
        return item

    # --- the view-model ---

    def _take(self) -> None:
        self._draw(self.vm.take_changes())

    def _draw(self, changes: Changes) -> None:
        followed = self._follow(changes.started)
        if changes.everything or followed:  # the whole log is drawn from the view-model: the new lines are in it
            if changes.everything:
                self._draw_all()
                return
            for key in changes.steps:
                self._draw_step(key)
            self._draw_run()
            self._draw_details()
            self._draw_log()
            return
        for key in changes.steps:
            self._draw_step(key)
        if changes.run:
            self._draw_run()
        if changes.run or set(self.selected) & changes.steps:
            self._draw_details()
        rows = self._rows()
        for row in rows:
            self._write_log(changes.lines.get(row.key, ()), presentation.log_prefix(row, rows))

    def _follow(self, started: tuple[StepKey, ...]) -> bool:
        """Following the run: select the last step that started (even when it has ended since: a fast step is still
        shown); True when the selection moved."""
        if not self.follow or self.vm.state().read_only or not started or (started[-1],) == self.selected:
            return False
        self._select(started[-1])
        return True

    def _select(self, key: StepKey) -> None:
        """Select a step from the window (following the run). The selection is set first: the item change it causes
        names it, and is not taken for the user's choice."""
        self.selected = (key,)
        self.tree.setCurrentItem(self._items[key])

    def _draw_all(self) -> None:
        for key in self._items:
            self._draw_step(key)
        self._draw_run()
        self._draw_runs()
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
        if key in self._groups:
            group_item, group = self._groups[key]
            group_item.setText(0, presentation.group_line(group, [self.vm.state().row(k) for k in group.keys]))

    def _draw_run(self) -> None:
        state = self.vm.state()
        run = state.run
        self.run_line.setText(presentation.view_line(run, state.viewing))
        colour = COLOURS[presentation.PHASE_TONES[run.phase]]
        self.run_line.setStyleSheet(f"color: {colour.name()}" if colour is not None else "")
        problems = presentation.diagnostic_lines((*run.diagnostics, *run.notices))
        self.run_line.setToolTip("\n".join(problems))
        idle = not self.vm.running and not state.read_only
        self.run_button.setEnabled(idle)
        self.clean_button.setEnabled(idle)
        self.profile.setEnabled(idle)
        self.save_button.setEnabled(idle)
        self.stop_button.setEnabled(self.vm.running)
        self._draw_profiles()

    def _draw_profiles(self) -> None:
        """The profile picker: refreshed when a profile was saved, on the current one."""
        state = self.vm.state()
        names = [a.profile.name for a in state.profiles]
        if names == [self.profile.itemText(i) for i in range(self.profile.count())]:
            return
        self.profile.blockSignals(True)
        self.profile.clear()
        for available in state.profiles:
            self.profile.addItem(available.profile.name)
            self.profile.setItemData(
                self.profile.count() - 1, available.profile.description, Qt.ItemDataRole.ToolTipRole
            )
        self.profile.setCurrentText(state.profile or "all")
        self.profile.blockSignals(False)

    def _draw_runs(self) -> None:
        """The run picker: the live run, then the past ones; refreshed only when they change."""
        state = self.vm.state()
        ids = tuple(r.run_id for r in state.runs)
        if ids == self._runs_shown:
            return
        self._runs_shown = ids
        self.shown.blockSignals(True)
        self.shown.clear()
        self.shown.addItem("live run", None)
        for run in state.runs:
            self.shown.addItem(f"{run.run_id[:19]}  {run.profile}  {run.state.value}", run.run_id)
        index = self.shown.findData(state.viewing) if state.viewing is not None else 0
        self.shown.setCurrentIndex(max(index, 0))
        self.shown.blockSignals(False)

    def _draw_details(self) -> None:
        while (item := self.action_row.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:  # detached at once: only the buttons of the selected step are left
                widget.setParent(None)
                widget.deleteLater()
        rows = self._rows()
        if not rows:
            self.details.setText("select a step")
            self.choices.hide()
            return
        self.details.setText("\n".join(presentation.selection_details(rows)))
        what = "the step" if len(rows) == 1 else f"its {len(rows)} steps"
        self._add_action("Retry", f"run {what} again, the default action", self._retry)
        for action in presentation.common_extras(rows):
            self._add_action(presentation.action_label(action), action.description, self._extra_slot(action.name))
        self.action_row.addStretch(1)
        self._draw_choices(rows)

    def _draw_choices(self, rows: tuple[StepRow, ...]) -> None:
        shown = presentation.all_checkouts(rows)
        self.choices.setVisible(shown)
        if not shown:
            return
        self.choices.setEnabled(not self.vm.running and not self.vm.state().read_only)
        one = len({r.key.id for r in rows}) == 1
        self.step_path.setVisible(one)
        self.step_path_button.setVisible(one)
        for box, value in (
            (self.step_mode, presentation.chosen_mode(rows)),
            (self.step_depth, presentation.chosen_depth(rows)),
        ):
            box.blockSignals(True)
            box.setCurrentIndex(max(box.findData(value), 0))
            box.blockSignals(False)
        if self._choices_for != self.selected:
            self._choices_for = self.selected
            self.step_ref.setText(presentation.chosen_ref(rows))
            self.step_ref.setCompleter(QCompleter(list(presentation.known_refs(rows)), self.step_ref))
            self.step_path.setText(presentation.chosen_path(rows))

    def _rows(self) -> tuple[StepRow, ...]:
        state = self.vm.state()
        return tuple(state.row(k) for k in self.selected)

    def _add_action(self, label: str, tooltip: str, slot: Callable[[], None]) -> None:
        button = QPushButton(label)
        button.setToolTip(tooltip)
        button.setEnabled(not self.vm.running and not self.vm.state().read_only)
        button.clicked.connect(slot)
        self.action_row.addWidget(button)

    def _draw_log(self) -> None:
        self.log.clear()
        rows = self._rows()
        for row in rows:
            self._write_log(self.vm.log(row.key), presentation.log_prefix(row, rows))

    def _write_log(self, lines: Sequence[LogLine], prefix: str) -> None:
        if not lines:
            return
        cursor = self.log.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        error, plain = QTextCharFormat(), QTextCharFormat()
        error.setForeground(QBrush(QColor("#c0392b")))
        for line in lines:
            if not self.log.document().isEmpty():
                cursor.insertBlock()
            cursor.insertText(prefix + line.text, error if line.stream is Stream.STDERR else plain)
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
        if name and not self.vm.running and not self.vm.state().read_only:
            self._show(self.vm.preview(name))

    def _step_mode_changed(self, mode: object) -> None:
        if self.selected:
            self._show(self.vm.set_checkout_mode(mode if isinstance(mode, CheckoutMode) else None, *self.selected))

    def _step_depth_changed(self, depth: object) -> None:
        if self.selected:
            self._show(self.vm.set_checkout_depth(depth if isinstance(depth, int) else None, *self.selected))

    def _step_ref_entered(self) -> None:
        if self.selected:
            self._show(self.vm.set_checkout_ref(self.step_ref.text(), *self.selected))

    def _step_path_entered(self) -> None:
        text = self.step_path.text().strip()
        if self.selected:
            self._show(self.vm.set_checkout_path(Path(text).expanduser() if text else None, *self.selected))

    def _choose_path(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Your own checkout", self.step_path.text() or str(Path.home()))
        if folder:
            self.step_path.setText(folder)
            self._step_path_entered()

    def _save(self) -> None:
        name = self.ask_profile_name()
        if name:
            self._show(self.vm.save_profile(name))

    def ask_profile_name(self) -> str | None:
        """The name of the profile to save; ``None``: cancelled. (A method: the tests answer it.)"""
        name, ok = QInputDialog.getText(
            self, "Save as profile", "Save the profile and the choices made here, as a new profile named:"
        )
        return name.strip() if ok and name.strip() else None

    def _shown_changed(self, index: int) -> None:
        run_id = self.shown.itemData(index)
        self._show(self.vm.view(run_id if isinstance(run_id, str) else None))

    def _follow_toggled(self, on: bool) -> None:
        self.follow = on
        running = [k for k, r in self.vm.state().rows.items() if r.status is StepStatus.RUNNING]
        if on and running:
            self._select(running[0])
            self._draw_details()
            self._draw_log()

    def _set_follow(self, on: bool) -> None:
        self.follow = on
        self.follow_button.blockSignals(True)
        self.follow_button.setChecked(on)
        self.follow_button.blockSignals(False)

    def _selection_changed(self, item: QTreeWidgetItem | None) -> None:
        keys = item.data(0, KEY_ROLE) if item is not None else None
        if not isinstance(keys, tuple) or keys == self.selected:  # the window's own move, or nothing new
            return
        self._set_follow(False)  # the user chose: the selection stays (Follow follows the run again)
        self.selected = keys
        self._draw_details()
        self._draw_log()

    def _run(self) -> None:
        self._set_follow(True)
        self._show(self.vm.run(self.profile.currentText()))

    def _retry(self) -> None:
        if self.selected:  # the selection stays: its log shows the retry
            self._show(self.vm.retry(*self.selected))

    def _extra_slot(self, action: str) -> Callable[[], None]:
        return lambda: self._extra(action)

    def _extra(self, action: str) -> None:
        if self.selected:
            self._show(self.vm.extra(action, *self.selected))

    def _clean(self, area: Area | None) -> None:
        self._show(self.vm.clean_workspace(area) if area is not None else self.vm.clean_history())

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt's name
        """Choices in no profile: asked to save them first. A run going on is stopped first: no process is left
        behind."""
        if self.vm.state().unsaved:
            answer = QMessageBox.question(
                self,
                "csorchestrator",
                "The checkout choices made here are in no profile yet: save them as a profile before closing?",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                defaultButton=QMessageBox.StandardButton.Save,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
            if answer == QMessageBox.StandardButton.Save:
                name = self.ask_profile_name()
                saved = self.vm.save_profile(name) if name else None
                if not isinstance(saved, Done):
                    if saved is not None:
                        self._show(saved)
                    event.ignore()
                    return
        self.vm.stop()
        self.vm.wait(10)
        event.accept()


def run_gui(session: Session) -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    window = MainWindow(session)
    window.show()
    return app.exec()
