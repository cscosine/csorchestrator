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

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QAction, QBrush, QCloseEvent, QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QCompleter,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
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
from csorchestrator.application.gui.discard import DiscardDialog
from csorchestrator.application.presentation import Tone
from csorchestrator.application.session import Session
from csorchestrator.application.view_model import (
    EVERY_FIELD,
    LOG_LINES,
    Changes,
    ChoiceField,
    Confirm,
    Discard,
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
from csorchestrator.engine.clean import Area, Kept
from csorchestrator.foundation.stream import Stream

COLOURS = {
    Tone.NEUTRAL: None,
    Tone.ACTIVE: QColor("#1f77b4"),
    Tone.GOOD: QColor("#2e8b57"),
    Tone.BAD: QColor("#c0392b"),
    Tone.MUTED: QColor("#888888"),
    Tone.WARNING: QColor("#d68910"),
    Tone.CHANGED: QColor("#8e44ad"),
    Tone.RECIPE: QColor("#1f77b4"),
}
KEY_ROLE = Qt.ItemDataRole.UserRole  # the step keys of a tree item: one step, or every variant of a step id
LINE_ROLE = Qt.ItemDataRole.UserRole  # a detail's line as text (details_text)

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
        self.profile_button = QToolButton()
        self.profile_button.setText("Profile")
        self.profile_button.setToolTip("save, copy, rename or delete the current profile")
        self.profile_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        profile_menu = QMenu(self.profile_button)
        self.profile_actions: dict[str, QAction] = {}
        for value, label, tooltip in presentation.PROFILE_ACTIONS:
            action = profile_menu.addAction(label)
            action.setToolTip(tooltip)
            action.triggered.connect(lambda _=False, value=value: self._profile_action(value))
            self.profile_actions[value] = action
        profile_menu.setToolTipsVisible(True)
        self.profile_button.setMenu(profile_menu)
        bar.addWidget(self.profile_button)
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
        self.choices_button = QToolButton()
        self.choices_button.setText("Choices")
        self.choices_button.setToolTip("the choices of every checkout")
        self.choices_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        choices_menu = QMenu(self.choices_button)
        for value, label, tooltip in presentation.RESETS:
            action = choices_menu.addAction(f"{label}: every checkout")
            action.setToolTip(tooltip)
            action.triggered.connect(lambda _=False, value=value: self._reset_choices(value, every=True))
        self.choices_button.setMenu(choices_menu)
        bar.addWidget(self.choices_button)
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
                    _bold(parent, 0)
                    for node in tree_item.nodes:
                        self._add_node(parent, node)
                    for key in tree_item.keys:
                        self._groups[key] = (parent, tree_item)
                case TreeNode():
                    self._add_node(root, tree_item)
                case _:  # pragma: no cover - mypy proves every item is matched
                    assert_never(tree_item)

        self.details = QTreeWidget()
        self.details.setObjectName("details")
        self.details.setColumnCount(3)
        self.details.setHeaderLabels(["", "value", "from"])
        self.details.setIndentation(12)
        self.details.setRootIsDecorated(False)
        header = self.details.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.action_row = QHBoxLayout()
        self._build_choices()
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(LOG_LINES)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log.setFont(QFont("monospace"))
        side = QWidget()
        column = QVBoxLayout(side)
        column.addWidget(self.details, stretch=3)
        column.addLayout(self.action_row)
        column.addWidget(self.choices)
        column.addWidget(self.log, stretch=2)

        splitter = QSplitter()
        splitter.addWidget(self.tree)
        splitter.addWidget(side)
        splitter.setSizes([450, 750])
        outer = QSplitter(Qt.Orientation.Vertical)
        outer.addWidget(splitter)
        outer.addWidget(self._build_problems())
        outer.setSizes([600, 160])
        self.setCentralWidget(outer)
        self.run_line = QLabel()
        self.statusBar().addPermanentWidget(self.run_line, 1)  # beside the messages, never hidden by them
        self.problem_count = QLabel()
        self.statusBar().addPermanentWidget(self.problem_count)

    def _build_problems(self) -> QWidget:
        """The problems panel: every problem in view by group and step, a level filter; one selected selects its
        step."""
        panel = QWidget()
        column = QVBoxLayout(panel)
        column.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        title = QLabel("Problems")
        title.setFont(QFont(title.font().family(), weight=QFont.Weight.Bold))
        self.problem_filter = QComboBox()
        self.problem_filter.setObjectName("problem-filter")
        for label, level in presentation.LEVEL_FILTERS:
            self.problem_filter.addItem(label, level)
        self.problem_filter.currentIndexChanged.connect(lambda _: self._draw_problems(force=True))
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(self.problem_filter)
        self.problems = QTreeWidget()
        self.problems.setObjectName("problems")
        self.problems.setHeaderLabels(["problem", "seen in", "code"])
        self.problems.setIndentation(14)
        header = self.problems.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.problems.itemClicked.connect(self._problem_clicked)
        self._problems_shown: tuple[object, ...] | None = None
        column.addLayout(head)
        column.addWidget(self.problems)
        return panel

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
        each shown in the details on the row of the value it changes; the text fields are filled when the selection
        changes, never while typed in. Under the details: the reset buttons, for checkouts only."""
        self.choices = QWidget()
        boxes = QHBoxLayout(self.choices)
        boxes.setContentsMargins(0, 0, 0, 0)
        self._editor_home = QWidget()  # the editors between two drawings of the details (never shown)
        self.step_mode = QComboBox()
        self.step_mode.setObjectName("step-mode")
        self.step_mode.setToolTip("the mode of the selected checkouts in the next runs, over every other choice")
        self.step_mode.currentIndexChanged.connect(lambda i: self._step_mode_changed(self.step_mode.itemData(i)))
        self.step_depth = QComboBox()
        self.step_depth.setObjectName("step-depth")
        for box in (self.step_mode, self.step_depth):
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.step_depth.setToolTip("the commits fetched for the selected checkouts, over every other choice")
        self.step_depth.currentIndexChanged.connect(lambda i: self._step_depth_changed(self.step_depth.itemData(i)))
        self.step_ref = QLineEdit()
        self.step_ref.setObjectName("step-ref")
        self.step_ref.editingFinished.connect(self._step_ref_entered)  # Enter, or the field left
        self.step_ref.textChanged.connect(self._mark_pending)
        self.step_path = QLineEdit()
        self.step_path.setObjectName("step-path")
        self.step_path.editingFinished.connect(self._step_path_entered)
        self.step_path.textChanged.connect(self._mark_pending)
        self.step_path_button = QPushButton("Folder…")
        self.step_path_button.setToolTip("choose the folder of your own checkout of it, used as it is")
        self.step_path_button.clicked.connect(self._choose_path)
        self.reset_buttons = []
        for value, label, tooltip in presentation.RESETS:
            button = QPushButton(label)
            button.setToolTip(f"{tooltip}; the selected checkouts")
            button.clicked.connect(lambda _=False, value=value: self._reset_choices(value, every=False))
            self.reset_buttons.append(button)
        for button in self.reset_buttons:
            boxes.addWidget(button)
        boxes.addStretch(1)
        self.path_editor = QWidget()
        path_row = QHBoxLayout(self.path_editor)
        path_row.setContentsMargins(0, 0, 0, 0)
        path_row.addWidget(self.step_path, stretch=1)
        path_row.addWidget(self.step_path_button)
        self._editors: dict[str, QWidget] = {
            "ref": self.step_ref,
            "depth": self.step_depth,
            "mode": self.step_mode,
            "path": self.path_editor,
        }
        for editor in self._editors.values():
            editor.setParent(self._editor_home)
        self._details_shape: object = None
        self._details_items: list[tuple[QTreeWidgetItem, presentation.Field]] = []
        self.choices.hide()
        self._choices_for: tuple[StepKey, ...] | None = None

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
            self._draw_problems()
            return
        self._draw_problems()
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
        self._draw_problems()

    def _draw_step(self, key: StepKey) -> None:
        row = self.vm.state().row(key)
        item = self._items[key]
        mark = presentation.STATUS_MARKS[row.status] if row.status is not None else " "
        name = row.key.scope.describe() if key in self._variants else row.label
        changed = presentation.changed(row)
        if changed:
            name += f" {presentation.CHANGED_MARK}"
        item.setText(0, f"{presentation.decision_mark(row.decision)} {mark} {name}")
        item.setText(1, presentation.status_text(row))
        item.setText(2, presentation.duration(row.duration_s))
        item.setToolTip(0, "\n".join([row.title or row.label, *(s.describe() for s in changed)]))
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
        self.choices_button.setEnabled(idle)
        self.profile.setEnabled(idle)
        self.profile_button.setEnabled(idle)
        usable = {value for value, _, _ in presentation.profile_actions(state)}
        for value, action in self.profile_actions.items():
            action.setEnabled(value in usable)
        self.stop_button.setEnabled(self.vm.running)
        self._draw_profiles()

    def _draw_profiles(self) -> None:
        """The profile picker: refreshed when a profile was saved, on the current one."""
        state = self.vm.state()
        names = [a.profile.name for a in state.profiles]
        if names == [self.profile.itemText(i) for i in range(self.profile.count())]:
            if self.profile.currentText() != (state.profile or "all"):
                self.profile.blockSignals(True)
                self.profile.setCurrentText(state.profile or "all")
                self.profile.blockSignals(False)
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

    def _draw_problems(self, *, force: bool = False) -> None:
        """Drawn anew only when the problems or the filter change: the panel keeps its scroll and what is open."""
        state = self.vm.state()
        found = presentation.problems(state)
        self.problem_count.setText(presentation.problem_counts(found))
        worst = max((presentation.LEVEL_RANK[p.level] for p in found), default=0)
        tone = {2: Tone.BAD, 1: Tone.WARNING}.get(worst)
        colour = COLOURS[tone] if tone is not None else None
        self.problem_count.setStyleSheet(f"color: {colour.name()}; font-weight: bold" if colour is not None else "")
        level = self.problem_filter.currentData()
        shown = presentation.at_least(found, level)
        if not force and tuple(shown) == self._problems_shown:
            return
        self._problems_shown = tuple(shown)
        self.problems.clear()
        for group in presentation.problem_groups(state, shown):
            parent = self.problems.invisibleRootItem()
            if group.title is not None:
                parent = QTreeWidgetItem(self.problems, [group.title])
                parent.setFirstColumnSpanned(True)
                _bold(parent, 0)
            for step in group.steps:
                step_item = QTreeWidgetItem(parent, [step.label])
                step_item.setFirstColumnSpanned(True)
                step_item.setData(0, KEY_ROLE, step.key)
                for problem in step.problems:
                    mark = presentation.PROBLEM_MARKS[problem.level]
                    item = QTreeWidgetItem(step_item, [f"{mark} {problem.message}", problem.source.value, problem.code])
                    item.setData(0, KEY_ROLE, step.key)
                    item.setToolTip(
                        0, "\n".join(p for p in (problem.message, problem.hint and f"hint: {problem.hint}") if p)
                    )
                    colour = COLOURS[presentation.LEVEL_TONES[problem.level]]
                    if colour is not None:
                        item.setForeground(0, QBrush(colour))
        self.problems.expandAll()

    def problems_text(self) -> str:
        """The panel as text: a line per group, step and problem (indented), for the tests."""
        lines: list[str] = []

        def walk(item: QTreeWidgetItem, depth: int) -> None:
            for child in _children(item):
                lines.append("  " * depth + child.text(0))
                walk(child, depth + 1)

        walk(self.problems.invisibleRootItem(), 0)
        return "\n".join(lines)

    def _problem_clicked(self, item: QTreeWidgetItem) -> None:
        key = item.data(0, KEY_ROLE)
        if isinstance(key, StepKey) and key in self._items:
            self.tree.setCurrentItem(self._items[key])
            self.tree.scrollToItem(self._items[key])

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

    def _draw_sections(self, rows: Sequence[StepRow]) -> None:
        """The details as a table: each step (its title), its sections, their fields (name, value, where from); the
        choices of the selected checkouts on the rows of the values they change. Drawn again in place when only the
        values changed: a field being typed in keeps its text and its focus."""
        sections = presentation.selection_sections(rows)
        editable = presentation.all_checkouts(rows) and not self.vm.state().read_only
        one = len({r.key.id for r in rows}) == 1
        inline = editable and len(rows) == 1
        shared = ("ref", "depth", "mode", *(("path",) if one else ())) if editable and not inline else ()
        shape = (
            tuple(
                (title, tuple((sec.title, tuple(f.name for f in sec.fields)) for sec in secs))
                for title, secs in sections
            ),
            inline,
            shared,
        )
        fields = [f for _, secs in sections for sec in secs for f in sec.fields]
        if shape == self._details_shape and len(fields) == len(self._details_items):
            for (item, _), field in zip(self._details_items, fields, strict=True):
                _fill_field(item, field)
            self._details_items = [(item, f) for (item, _), f in zip(self._details_items, fields, strict=True)]
            return
        for editor in self._editors.values():  # out of the rows before they go (a row's widgets go with it)
            editor.setParent(self._editor_home)
        self.details.clear()
        self._details_shape, self._details_items = shape, []
        if not rows:
            QTreeWidgetItem(self.details, ["select a step"]).setFirstColumnSpanned(True)
            return
        if shared:
            head = QTreeWidgetItem(self.details, [f"the {len(rows)} selected checkouts"])
            head.setFirstColumnSpanned(True)
            _bold(head, 0)
            for name in shared:
                self._place_editor(QTreeWidgetItem(head, [name]), name)
        for title, secs in sections:
            step = QTreeWidgetItem(self.details, [title])
            step.setData(0, LINE_ROLE, title)
            step.setFirstColumnSpanned(True)
            _bold(step, 0)
            for section in secs:
                head = QTreeWidgetItem(step, [section.title])
                head.setFirstColumnSpanned(True)
                head.setForeground(0, QBrush(COLOURS[Tone.MUTED]))
                for f in section.fields:
                    item = QTreeWidgetItem(head)
                    _fill_field(item, f)
                    self._details_items.append((item, f))
                    choice = presentation.CHOICE_FIELDS.get(f.name)
                    if inline and section.title == "checkout" and choice is not None:
                        self._place_editor(item, choice)
        self.details.expandAll()

    def _place_editor(self, item: QTreeWidgetItem, choice: str) -> None:
        """A choice's editor in the value cell of ``item`` (in a holder of the row: the editor outlives the row)."""
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        editor = self._editors[choice]
        row.addWidget(editor)
        if choice in ("depth", "mode"):
            row.addStretch(1)
        editor.show()
        item.setText(1, "")
        self.details.setItemWidget(item, 1, holder)

    def details_text(self) -> str:
        """The details as text, a line per step title and field, as ``presentation.selection_details``."""
        lines: list[str] = []
        for step in _children(self.details.invisibleRootItem()):
            if step.data(0, LINE_ROLE) is None:  # the choices of the selection: editors, no text of their own
                continue
            lines += ([""] if lines else []) + [str(step.data(0, LINE_ROLE) or step.text(0))]
            lines += [str(f.data(0, LINE_ROLE)) for section in _children(step) for f in _children(section)]
        return "\n".join(lines)

    def _draw_details(self) -> None:
        while (item := self.action_row.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:  # detached at once: only the buttons of the selected step are left
                widget.setParent(None)
                widget.deleteLater()
        rows = self._rows()
        self._draw_sections(rows)
        if not rows:
            self.choices.hide()
            return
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
        enabled = not self.vm.running and not self.vm.state().read_only
        self.choices.setEnabled(enabled)
        for editor in self._editors.values():
            editor.setEnabled(enabled)
        one = len({r.key.id for r in rows}) == 1
        self.step_path.setVisible(one)
        self.step_path_button.setVisible(one)
        self.step_ref.setPlaceholderText(f"{presentation.shown_value(rows, 'ref')}  (a branch, tag or commit; Enter)")
        own = presentation.shown_value(rows, "your own checkout")
        folder = presentation.shown_value(rows, "folder")
        self.step_path.setPlaceholderText(own or f"folder {folder}; or the folder of your own checkout (Enter)")
        for box, options, value in (
            (self.step_mode, presentation.mode_options(rows), presentation.chosen_mode(rows)),
            (self.step_depth, presentation.depth_options(rows), presentation.chosen_depth(rows)),
        ):
            _fill(box, options, value)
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
            case Discard(workspace=workspace, kept=kept, go=discard):
                ticked = self.ask_discard(workspace, kept)
                if ticked is not None:
                    self._show(discard(ticked))
            case _:  # pragma: no cover - mypy proves every request is matched
                assert_never(request)

    # --- the user ---

    def _profile_changed(self, name: str) -> None:
        if not name or self.vm.running or self.vm.state().read_only:
            return
        current = self.vm.state().profile or "all"
        if name != current and not self._leave(f"switching to profile {name}"):
            self.profile.blockSignals(True)  # stay: the picker back on the current profile
            self.profile.setCurrentText(current)
            self.profile.blockSignals(False)
            return
        self._show(self.vm.preview(name))

    def _step_mode_changed(self, mode: object) -> None:
        if not self.selected:
            return
        if mode == presentation.RECIPE_VALUE:
            self._show(self.vm.set_to_recipe({ChoiceField.MODE}, *self.selected))
        else:
            self._show(self.vm.set_checkout_mode(mode if isinstance(mode, CheckoutMode) else None, *self.selected))

    def _step_depth_changed(self, depth: object) -> None:
        if not self.selected:
            return
        if depth == presentation.RECIPE_VALUE:
            self._show(self.vm.set_to_recipe({ChoiceField.DEPTH}, *self.selected))
        else:
            self._show(self.vm.set_checkout_depth(depth if isinstance(depth, int) else None, *self.selected))

    def _reset_choices(self, value: str, *, every: bool) -> None:
        keys = presentation.checkout_keys(self.vm.state().rows.values()) if every else self.selected
        if value == presentation.TO_RECIPE[0]:
            self._show(self.vm.set_to_recipe(EVERY_FIELD, *keys))
        else:
            self._show(self.vm.undo_choices(*keys))
        self._choices_for = None  # the text fields filled again

    def _step_ref_entered(self) -> None:
        rows = self._rows()
        if presentation.all_checkouts(rows) and self.step_ref.text().strip() != presentation.chosen_ref(rows):
            self._show(self.vm.set_checkout_ref(self.step_ref.text(), *self.selected))
        self._mark_pending()

    def _step_path_entered(self) -> None:
        rows = self._rows()
        text = self.step_path.text().strip()
        if presentation.all_checkouts(rows) and text != presentation.chosen_path(rows):
            self._show(self.vm.set_checkout_path(Path(text).expanduser() if text else None, *self.selected))
        self._mark_pending()

    def _mark_pending(self) -> None:
        """A value typed and not applied yet: marked, until Enter or the field is left."""
        rows = self._rows()
        for field, chosen in (
            (self.step_ref, presentation.chosen_ref(rows)),
            (self.step_path, presentation.chosen_path(rows)),
        ):
            pending = field.text().strip() != chosen
            field.setStyleSheet("border: 2px solid #d68910;" if pending else "")
            field.setToolTip("typed, not applied yet: Enter, or leave the field" if pending else "")

    def _choose_path(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Your own checkout", self.step_path.text() or str(Path.home()))
        if folder:
            self.step_path.setText(folder)
            self._step_path_entered()

    def _profile_action(self, value: str) -> None:
        match value:
            case "save":
                self._show(self.vm.overwrite_profile())
            case "save-as":
                name = self.ask_profile_name("Save the profile and the choices made here, as a new profile named:")
                if name:
                    self._show(self.vm.save_profile(name))
            case "duplicate":
                name = self.ask_profile_name("A copy of the profile, as it is saved, named:")
                if name:
                    self._show(self.vm.duplicate_profile(name))
            case "rename":
                name = self.ask_profile_name("The new name of the profile:")
                if name:
                    self._show(self.vm.rename_profile(name))
            case "delete":
                self._show(self.vm.delete_profile())
            case "discard":
                self._show(self.vm.discard_choices())
        self._choices_for = None  # the text fields filled again
        self._draw_all()

    def _leave(self, leaving: str) -> bool:
        """Choices not saved in the current profile: asked what to do with them first; False: stay."""
        state = self.vm.state()
        if not state.unsaved:
            return True
        answer = self.ask_leave(presentation.leave_question(state, leaving), own=state.own)
        if answer is None:
            return False
        if answer == "discard":
            self._show(self.vm.discard_choices())
            return True
        if answer == "save":
            done = self.vm.overwrite_profile()
        else:
            name = self.ask_profile_name("Save the profile and the choices made here, as a new profile named:")
            if not name:
                return False
            done = self.vm.save_profile(name)
        self._show(done)
        return isinstance(done, Done)

    def ask_leave(self, question: str, *, own: bool) -> str | None:
        """``save`` (one's own profile only), ``save-as``, ``discard``; ``None``: stay. (A method: the tests answer
        it.)"""
        box = QMessageBox(QMessageBox.Icon.Question, "csorchestrator", question, parent=self)
        buttons = {}
        if own:
            buttons["save"] = box.addButton("Save", QMessageBox.ButtonRole.AcceptRole)
        buttons["save-as"] = box.addButton("Save as…", QMessageBox.ButtonRole.AcceptRole)
        buttons["discard"] = box.addButton("Discard", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(buttons.get("save", buttons["save-as"]))
        box.exec()
        clicked = box.clickedButton()
        return (
            next((name for name, button in buttons.items() if button is clicked), None)
            if clicked is not cancel
            else None
        )

    def ask_discard(self, workspace: Path, kept: tuple[Kept, ...]) -> tuple[Path, ...] | None:
        """The checkouts with local work to delete too (none: all kept); ``None``: the clean cancelled. (A method:
        the tests answer it.)"""
        dialog = DiscardDialog(workspace, kept, self)
        return dialog.ticked() if dialog.exec() == QDialog.DialogCode.Accepted else None

    def ask_profile_name(self, prompt: str) -> str | None:
        """A profile name; ``None``: cancelled. (A method: the tests answer it.)"""
        name, ok = QInputDialog.getText(self, "Profile", prompt)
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

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt's name
        """The window got the focus: the checkouts read again (the developer may have changed them meanwhile)."""
        super().changeEvent(event)
        if event.type() is QEvent.Type.ActivationChange and self.isActiveWindow():
            self.vm.refresh_checkouts(background=True)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt's name
        """Choices in no profile: asked to save them first. A run going on is stopped first: no process is left
        behind."""
        if not self._leave("closing"):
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


def _bold(item: QTreeWidgetItem, column: int) -> None:
    font = item.font(column)
    font.setBold(True)
    item.setFont(column, font)


def _fill_field(item: QTreeWidgetItem, f: presentation.Field) -> None:
    """A row of the details: name, value, where from, in the field's tone."""
    for column, text in enumerate((("  " if f.under else "") + f.name, f.value, f.note)):
        if column != 1 or item.treeWidget() is None or item.treeWidget().itemWidget(item, 1) is None:
            item.setText(column, text)
    item.setData(0, LINE_ROLE, f.line())
    item.setToolTip(1, f.value)
    item.setToolTip(2, f.note)
    colour = COLOURS[f.tone]
    item.setForeground(1, QBrush(colour) if colour is not None else QBrush())
    item.setForeground(2, QBrush(colour) if colour is not None and f.tone is Tone.CHANGED else QBrush())
    for column in (1, 2):
        font = item.font(column)
        font.setBold(f.tone is Tone.CHANGED and column == 1)
        item.setFont(column, font)


def _children(item: QTreeWidgetItem) -> list[QTreeWidgetItem]:
    return [c for c in (item.child(i) for i in range(item.childCount())) if c is not None]


def _fill(box: QComboBox, options: Sequence[tuple[str, presentation.Option]], current: presentation.Option) -> None:
    """The options of a choice box (their labels say the default and the recipe's value of the selection), the
    current one selected; the recipe's in its colour. No signal: only the user's change is a choice."""
    box.blockSignals(True)
    box.clear()
    for label, value in options:
        box.addItem(label, value)
    recipe = box.findData(presentation.RECIPE_VALUE)
    box.setItemData(recipe, QBrush(COLOURS[Tone.RECIPE]), Qt.ItemDataRole.ForegroundRole)
    box.setCurrentIndex(max(box.findData(current), 0) if current is not None else 0)
    box.blockSignals(False)
