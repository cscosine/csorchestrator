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
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import assert_never

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QAction, QBrush, QCloseEvent, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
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
    QTabWidget,
    QToolBar,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from csorchestrator.application import palette, presentation
from csorchestrator.application.checkouts import ChoiceField
from csorchestrator.application.gui.colours import border_style, colour, text_style, tone_colour, use_accent
from csorchestrator.application.gui.discard import DiscardDialog
from csorchestrator.application.gui.flow import flow_widget
from csorchestrator.application.gui.graph import GraphView
from csorchestrator.application.gui.icon import app_icon, own_taskbar_entry
from csorchestrator.application.gui.profile_editor import ProfileEditorDialog
from csorchestrator.application.gui.start import StartDialog
from csorchestrator.application.presentation import Tone
from csorchestrator.application.profile_editor import ProfileEditor
from csorchestrator.application.session import Session
from csorchestrator.application.start import StartModel
from csorchestrator.application.view_model import (
    LOG_LINES,
    RECIPE_OPTION,
    Changes,
    ChoicesForm,
    Confirm,
    Discard,
    Done,
    FormPlace,
    GroupNode,
    LogLine,
    Option,
    Place,
    ProviderPick,
    Refused,
    Request,
    Reset,
    RunViewModel,
    Started,
    StepRow,
    TreeNode,
    provider_picks,
)
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.scope import Variant
from csorchestrator.engine.clean import Area, Kept
from csorchestrator.foundation.stream import Stream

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
        self._items: dict[StepKey, QTreeWidgetItem] = {}
        self._variants: set[StepKey] = set()
        self._groups: dict[StepKey, tuple[QTreeWidgetItem, GroupNode]] = {}  # each step of a group: its group's item
        self._containers: list[tuple[QTreeWidgetItem, tuple[StepKey, ...]]] = []  # groups, step ids with variants
        self._variant_items: dict[StepKey, tuple[QTreeWidgetItem, TreeNode]] = {}  # a variant: its step id's item
        self._opened_alone: set[int] = set()  # the step ids opened because one variant of them is shown
        self._runs_shown: tuple[str, ...] = ()
        self.open_button: QToolButton | None = None  # the selected step's Open menu, when it has folders
        self.setWindowTitle(presentation.window_title(session.recipe.name))
        self.resize(1200, 750)
        self._build()
        self._show(self.vm.preview(ALL.name))
        self._show_selection()  # the view-model's first step
        self._draw_all()

    # --- layout ---

    def _build(self) -> None:
        file_menu = self.menuBar().addMenu(presentation.FILE_MENU)
        self.open_action = file_menu.addAction(presentation.OPEN_OTHER)
        self.open_action.triggered.connect(lambda _=False: self.open_other())
        self.recent_menu = file_menu.addMenu(presentation.OPEN_RECENT)
        self.recent_menu.aboutToShow.connect(self._draw_recent_menu)
        self.folders_menu = file_menu.addMenu(presentation.PROJECT_FOLDERS)
        self.folders_menu.aboutToShow.connect(
            lambda: self.fill_places_menu(self.folders_menu, self.vm.project_places())
        )
        self.workspace_menu = file_menu.addMenu(presentation.WORKSPACE_MENU)
        self.workspace_menu.aboutToShow.connect(self._draw_workspace_menu)
        self.workspace_where = self.workspace_menu.addAction("")
        self.workspace_where.setEnabled(False)
        self.workspace_menu.addSeparator()
        self.move_action = self.workspace_menu.addAction(presentation.MOVE_WORKSPACE)
        self.move_action.setToolTip(presentation.MOVE_WORKSPACE_TIP)
        self.move_action.triggered.connect(lambda _=False: self.move_workspace())
        self.home_action = self.workspace_menu.addAction(presentation.WORKSPACE_HOME)
        self.home_action.setToolTip(presentation.MOVE_WORKSPACE_TIP)
        self.home_action.triggered.connect(lambda _=False: self._show(self.vm.move_workspace(None)))
        self.workspace_menu.setToolTipsVisible(True)
        self.report_menu = file_menu.addMenu(presentation.REPORT)  # the toolbar's too
        self.copy_report = self.report_menu.addAction(presentation.COPY_MARKDOWN)
        self.copy_report.triggered.connect(lambda _=False: self._copy_report())
        self.save_report = self.report_menu.addAction(presentation.SAVE_MARKDOWN)
        self.save_report.triggered.connect(lambda _=False: self._save_report())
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
        bar.addWidget(QLabel(f" {presentation.PROFILE_PICKER} "))
        bar.addWidget(self.profile)
        self.profile_button = QToolButton()
        self.profile_button.setText(presentation.PROFILE)
        self.profile_button.setToolTip(presentation.PROFILE_TIP)
        self.profile_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        profile_menu = QMenu(self.profile_button)
        self.profile_actions: dict[presentation.ProfileAction, QAction] = {}
        for entry, label, tooltip in presentation.PROFILE_ACTIONS:
            action = profile_menu.addAction(label)
            action.setToolTip(tooltip)
            action.triggered.connect(lambda _=False, entry=entry: self._profile_action(entry))
            self.profile_actions[entry] = action
        profile_menu.setToolTipsVisible(True)
        self.profile_button.setMenu(profile_menu)
        bar.addWidget(self.profile_button)
        self.run_button = QPushButton(presentation.RUN)
        self.stop_button = QPushButton(presentation.STOP)
        for button, slot in ((self.run_button, self._run), (self.stop_button, self.vm.stop)):
            button.clicked.connect(slot)
            bar.addWidget(button)
        self.clean_button = QToolButton()
        self.clean_button.setText(presentation.CLEAN)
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
        self.choices_button.setText(presentation.CHOICES)
        self.choices_button.setToolTip(presentation.CHOICES_TIP)
        self.choices_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        choices_menu = QMenu(self.choices_button)
        for reset, label, tooltip in presentation.RESETS:
            action = choices_menu.addAction(presentation.every_checkout(label))
            action.setToolTip(tooltip)
            action.triggered.connect(lambda _=False, reset=reset: self._reset_choices(reset, every=True))
        self.choices_button.setMenu(choices_menu)
        bar.addWidget(self.choices_button)
        self.follow_button = QPushButton(presentation.FOLLOW)
        self.follow_button.setCheckable(True)
        self.follow_button.setChecked(True)
        self.follow_button.setToolTip(presentation.FOLLOW_TIP)
        self.follow_button.toggled.connect(self._follow_toggled)
        bar.addWidget(self.follow_button)
        self.only_running_button = QPushButton(presentation.ONLY_RUNNING)
        self.only_running_button.setCheckable(True)
        self.only_running_button.setToolTip(presentation.ONLY_RUNNING_TIP)
        self.only_running_button.toggled.connect(self.vm.set_only_running)
        bar.addWidget(self.only_running_button)
        self.shown = QComboBox()
        self.shown.setMinimumContentsLength(40)
        self.shown.addItem(presentation.LIVE_RUN, None)
        self.shown.currentIndexChanged.connect(self._shown_changed)
        bar.addWidget(QLabel(f"  {presentation.SHOW} "))
        bar.addWidget(self.shown)
        self.report_button = QToolButton()
        self.report_button.setText(presentation.REPORT)
        self.report_button.setToolTip(presentation.REPORT_TIP)
        self.report_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.report_button.setMenu(self.report_menu)
        bar.addWidget(self.report_button)
        self._build_variants()
        self._build_providers()

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(list(presentation.STEP_COLUMNS))
        self.tree.setColumnWidth(0, 260)
        self.tree.setColumnWidth(1, 220)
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
                    self._containers.append((parent, tree_item.keys))
                case TreeNode():
                    self._add_node(root, tree_item)
                case _:  # pragma: no cover - mypy proves every item is matched
                    assert_never(tree_item)

        self.details = QTreeWidget()
        self.details.setObjectName("details")
        self.details.setColumnCount(3)
        self.details.setHeaderLabels(list(presentation.DETAIL_COLUMNS))
        self.details.setIndentation(12)
        self.details.setRootIsDecorated(False)
        header = self.details.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.configuration_row = QHBoxLayout()
        self.action_box, self.action_row = flow_widget()  # the step's actions wrap: never wider than the window
        self._build_choices()
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(LOG_LINES)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log.setFont(QFont("monospace"))
        side = QWidget()
        column = QVBoxLayout(side)
        column.addWidget(self.details, stretch=3)
        column.addLayout(self.configuration_row)
        column.addWidget(self.action_box)
        column.addWidget(self.choices)
        column.addWidget(self.log, stretch=2)

        self.graph = GraphView(self.vm.state().graph, self._graph_clicked)
        self.steps_tabs = QTabWidget()
        self.steps_tabs.addTab(self.tree, presentation.STEPS_TAB)
        graph_tab = QWidget()
        graph_column = QVBoxLayout(graph_tab)
        graph_column.setContentsMargins(4, 4, 4, 4)
        self.dependencies_only = QCheckBox(presentation.DEPENDENCIES_ONLY)
        self.dependencies_only.setObjectName("dependencies-only")
        self.dependencies_only.setToolTip(presentation.DEPENDENCIES_ONLY_TIP)
        self.dependencies_only.toggled.connect(self.vm.set_dependencies_only)
        graph_column.addWidget(self.dependencies_only)
        graph_column.addWidget(self.graph)
        self.steps_tabs.addTab(graph_tab, presentation.GRAPH_TAB)
        self.steps_tabs.setTabToolTip(1, presentation.GRAPH_TIP)
        if self.variants_table is not None:
            self.steps_tabs.addTab(self.variants_table, presentation.VARIANTS_TAB)
            self.steps_tabs.setTabToolTip(self.steps_tabs.indexOf(self.variants_table), presentation.VARIANTS_TIP)
        if self.providers_table is not None:
            self.steps_tabs.addTab(self.providers_table, presentation.PROVIDERS_TAB)
            self.steps_tabs.setTabToolTip(self.steps_tabs.indexOf(self.providers_table), presentation.PROVIDERS_TIP)
        splitter = QSplitter()
        splitter.addWidget(self.steps_tabs)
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
        title = QLabel(presentation.PROBLEMS)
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
        self.problems.setHeaderLabels(list(presentation.PROBLEM_COLUMNS))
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
        if node.title:
            _bold(variants, 0)
        self._containers.append((variants, node.keys))
        for key in node.keys:
            self._items[key] = self._item(variants, key)
            self._variants.add(key)
            self._variant_items[key] = (variants, node)  # collapsed: its line sums its variants up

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
        self.step_mode.setToolTip(presentation.MODE_TIP)
        self.step_mode.currentIndexChanged.connect(lambda i: self._picked(ChoiceField.MODE, self.step_mode.itemData(i)))
        self.step_depth = QComboBox()
        self.step_depth.setObjectName("step-depth")
        for box in (self.step_mode, self.step_depth):
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.step_depth.setToolTip(presentation.DEPTH_TIP)
        self.step_depth.currentIndexChanged.connect(
            lambda i: self._picked(ChoiceField.DEPTH, self.step_depth.itemData(i))
        )
        self.step_ref = QLineEdit()
        self.step_ref.setObjectName("step-ref")
        self.step_ref.editingFinished.connect(lambda: self._typed(ChoiceField.REF))  # Enter, or the field left
        self.step_ref.textChanged.connect(self._mark_pending)
        self.step_path = QLineEdit()
        self.step_path.setObjectName("step-path")
        self.step_path.editingFinished.connect(lambda: self._typed(ChoiceField.PATH))
        self.step_path.textChanged.connect(self._mark_pending)
        self.step_path_button = QPushButton(presentation.FOLDER)
        self.step_path_button.setToolTip(presentation.FOLDER_TIP)
        self.step_path_button.clicked.connect(self._choose_path)
        self.reset_buttons = []
        for reset, label, tooltip in presentation.RESETS:
            button = QPushButton(label)
            button.setToolTip(presentation.for_selection(tooltip))
            button.clicked.connect(lambda _=False, reset=reset: self._reset_choices(reset, every=False))
            self.reset_buttons.append(button)
        for button in self.reset_buttons:
            boxes.addWidget(button)
        boxes.addStretch(1)
        self.path_editor = QWidget()
        path_row = QHBoxLayout(self.path_editor)
        path_row.setContentsMargins(0, 0, 0, 0)
        self.step_workspace = QCheckBox(presentation.WORKSPACE)
        self.step_workspace.setObjectName("step-workspace")
        self.step_workspace.setToolTip(presentation.WORKSPACE_TIP)
        self.step_workspace.toggled.connect(self._workspace_toggled)
        path_row.addWidget(self.step_path, stretch=1)
        path_row.addWidget(self.step_path_button)
        path_row.addWidget(self.step_workspace)
        self._editors: dict[ChoiceField, QWidget] = {
            ChoiceField.REF: self.step_ref,
            ChoiceField.DEPTH: self.step_depth,
            ChoiceField.MODE: self.step_mode,
            ChoiceField.PATH: self.path_editor,
        }
        self._texts = {ChoiceField.REF: self.step_ref, ChoiceField.PATH: self.step_path}
        for editor in self._editors.values():
            editor.setParent(self._editor_home)
        self._details_shape: object = None
        self._details_items: list[tuple[QTreeWidgetItem, presentation.Field]] = []
        self.choices.hide()
        self._choices_for: tuple[StepKey, ...] | None = None
        self._refs_shown: tuple[str, ...] | None = None

    def _item(self, parent: QTreeWidgetItem, key: StepKey) -> QTreeWidgetItem:
        item = QTreeWidgetItem(parent)
        item.setData(0, KEY_ROLE, (key,))
        return item

    # --- the view-model ---

    def _take(self) -> None:
        self._draw(self.vm.take_changes())

    @property
    def selected(self) -> Keys:
        return self.vm.state().selected

    def _draw(self, changes: Changes) -> None:
        if changes.selection:
            self._show_selection()
        if (
            changes.everything or changes.selection
        ):  # the whole log is drawn from the view-model: the new lines are in it
            if changes.everything:
                self._draw_all()
                return
            self._draw_steps(changes.steps)
            self._draw_run()
            self._draw_details()
            self._draw_log()
            self._draw_problems()
            return
        self._draw_problems()
        self._draw_steps(changes.steps)
        if changes.run:
            self._draw_run()
        if changes.run or set(self.selected) & changes.steps:
            self._draw_details()
        rows = self._rows()
        for row in rows:
            self._write_log(changes.lines.get(row.key, ()), presentation.log_prefix(row, rows))

    def _show_selection(self) -> None:
        """The tree's current item on the view-model's selection, when it is one step (the view-model's move: the item
        change it causes names the selection, and is not taken for the user's choice)."""
        selected = self.selected
        if (
            len(selected) == 1
            and selected[0] in self._items
            and self.tree.currentItem() is not self._items[selected[0]]
        ):
            item = self._items[selected[0]]
            if selected[0] in self._variant_items:  # a variant (the running one, followed): its step id opened
                self._variant_items[selected[0]][0].setExpanded(True)
            self.tree.setCurrentItem(item)
        self.graph.show_selection(selected)

    def _draw_all(self) -> None:
        state = self.vm.state()
        if state.graph is not self.graph.graph:  # with or without the standalone repositories
            self.graph.lay_out(state.graph)
            self.graph.show_selection(state.selected)
        self.dependencies_only.blockSignals(True)
        self.dependencies_only.setChecked(state.dependencies_only)
        self.dependencies_only.blockSignals(False)
        self._draw_steps(self._items)
        self.tree.resizeColumnToContents(0)  # the names whole: the columns after them have room to spare
        self._draw_shown()
        self._draw_run()
        self._draw_runs()
        self._draw_details()
        self._draw_log()
        self._draw_problems()

    def _draw_steps(self, keys: Iterable[StepKey]) -> None:
        """The rows of these steps, then the line of each group they are in, from one state of the view-model."""
        state = self.vm.state()
        groups: dict[int, tuple[QTreeWidgetItem, GroupNode]] = {}
        parents: dict[int, tuple[QTreeWidgetItem, TreeNode]] = {}
        variants = False
        for key in keys:
            self._draw_step(state.row(key))
            variants = variants or bool(key.scope.variants())
            if key in self._groups:
                groups.setdefault(id(self._groups[key][0]), self._groups[key])
            if key in self._variant_items:
                parents.setdefault(id(self._variant_items[key][0]), self._variant_items[key])
        for group_item, group in groups.values():
            rows = [state.row(k) for k in group.keys if state.in_view(k)]
            group_item.setText(0, presentation.group_line(group, rows))
        for parent, node in parents.values():
            parent.setText(0, presentation.variants_line(node, [state.row(k) for k in node.keys if state.in_view(k)]))
        if variants:  # their counts in the Variants tab
            self._draw_variants()
        self._draw_providers()
        self.graph.draw(state)

    def _draw_step(self, row: StepRow) -> None:
        key = row.key
        item = self._items[key]
        mark = presentation.STATUS_MARKS[row.status] if row.status is not None else " "
        name = presentation.step_name(row, short=key in self._variants)
        changed = presentation.changed(row)
        if changed:
            name += f" {presentation.CHANGED_MARK}"
        item.setText(0, f"{presentation.decision_mark(row.decision)} {mark} {name}")
        item.setText(1, presentation.plan_text(row))
        item.setText(2, presentation.status_text(row))
        item.setText(3, presentation.duration(row.duration_s))
        item.setToolTip(0, "\n".join([row.title or row.label, *(s.describe() for s in changed)]))
        colour = tone_colour(presentation.tone(row))
        for column in range(len(presentation.STEP_COLUMNS)):
            item.setForeground(column, QBrush(colour) if colour is not None else QBrush())

    def _build_variants(self) -> None:
        """The Variants tab: a row per variant of the recipe, a check box for those that run here (none: no tab)."""
        self.variants_table: QTreeWidget | None = None
        self._variant_items_by: dict[Variant, QTreeWidgetItem] = {}
        view = self.vm.variants_view()
        if view is None:
            return
        table = QTreeWidget()
        table.setObjectName("variants")
        table.setHeaderLabels(list(presentation.VARIANT_COLUMNS))
        table.setRootIsDecorated(False)
        header = table.header()
        header.setStretchLastSection(True)
        for column in range(len(presentation.VARIANT_COLUMNS) - 1):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for row in view.rows:
            item = QTreeWidgetItem(table, [row.name, "", ""])
            for column in range(len(presentation.VARIANT_COLUMNS)):
                item.setToolTip(column, presentation.variant_tip(row))
            self._variant_items_by[row.variant] = item
        table.itemChanged.connect(self._variant_changed)
        self.variants_table = table

    def _build_providers(self) -> None:
        """The Providers tab: the providers' variants taken that are not the build variant's own, one row each, its
        step selected on a click (a recipe without providers: no tab)."""
        self.providers_table: QTreeWidget | None = None
        self._picks: tuple[ProviderPick, ...] = ()
        if provider_picks(self.vm.state()) is None:
            return
        table = QTreeWidget()
        table.setObjectName("providers")
        table.setHeaderLabels(list(presentation.PICK_COLUMNS))
        table.setRootIsDecorated(False)
        table.setToolTip(presentation.NO_PICKS)
        for column in range(len(presentation.PICK_COLUMNS) - 1):
            table.header().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        table.itemClicked.connect(self._pick_clicked)
        self.providers_table = table

    def _draw_providers(self) -> None:
        """The Providers tab, drawn again when its picks changed; its name counts them."""
        table = self.providers_table
        state = self.vm.state()
        picks = provider_picks(state)
        if table is None or picks is None or picks == self._picks:
            return
        self._picks = picks
        table.clear()
        for pick in picks:
            columns = presentation.pick_columns(pick, state)
            item = QTreeWidgetItem(table, list(columns))
            for column, text in enumerate(columns):
                item.setToolTip(column, text)
        self.steps_tabs.setTabText(self.steps_tabs.indexOf(table), presentation.providers_tab(picks))

    def _pick_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        """A pick clicked: its provide step selected in the Steps tab (its details, its log)."""
        table = self.providers_table
        if table is None:
            return
        index = table.indexOfTopLevelItem(item)
        key = self._picks[index].key if 0 <= index < len(self._picks) else None
        if key in self._items:
            self.tree.setCurrentItem(self._items[key])
            self.tree.scrollToItem(self._items[key])
            self.steps_tabs.setCurrentWidget(self.tree)

    def _variant_changed(self, item: QTreeWidgetItem, column: int) -> None:
        """A check box of the Variants tab clicked: the variant on or off for the runs."""
        variant = next((v for v, i in self._variant_items_by.items() if i is item), None)
        if column != 0 or variant is None:
            return
        request = self.vm.set_variant(variant, item.checkState(0) == Qt.CheckState.Checked)
        if request is not None:
            self._show(request)

    def _draw_variants(self) -> None:
        """The Variants tab: each variant here or why not, on or off, its steps; the tab's name counts those on."""
        view = self.vm.variants_view()
        table = self.variants_table
        if view is None or table is None:
            return
        state = self.vm.state()
        table.blockSignals(True)  # drawn, not clicked
        for row in view.rows:
            item = self._variant_items_by[row.variant]
            item.setText(1, presentation.variant_steps([state.row(k) for k in row.keys]))
            item.setText(2, presentation.variant_here(row))
            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            if row.runs_here:
                item.setCheckState(0, Qt.CheckState.Checked if row.on else Qt.CheckState.Unchecked)
                if view.enabled:
                    flags |= Qt.ItemFlag.ItemIsUserCheckable
            item.setFlags(flags)
            colour = tone_colour(presentation.variant_tone(row))
            for column in range(len(presentation.VARIANT_COLUMNS)):
                item.setForeground(column, QBrush(colour) if colour is not None else QBrush())
        table.blockSignals(False)
        index = self.steps_tabs.indexOf(table)
        self.steps_tabs.setTabText(index, presentation.variants_tab(view))

    def _draw_run(self) -> None:
        state = self.vm.state()
        run = state.run
        self.run_line.setText(presentation.view_line(run, state.viewing))
        self.run_line.setStyleSheet(text_style(presentation.PHASE_TONES[run.phase]))
        problems = presentation.diagnostic_lines((*run.diagnostics, *run.notices))
        self.run_line.setToolTip("\n".join(problems))
        idle = not self.vm.running and not state.read_only
        self.run_button.setEnabled(idle)
        self.clean_button.setEnabled(idle)
        self.choices_button.setEnabled(idle)
        self.report_button.setEnabled(state.reportable)
        self.report_menu.setEnabled(state.reportable)
        self.profile.setEnabled(idle)
        self.profile_button.setEnabled(idle)
        self._draw_variants()
        self._draw_profile_menu()
        self.stop_button.setEnabled(self.vm.running)
        self._draw_follow()
        self._draw_profiles()

    def _draw_profile_menu(self) -> None:
        """The Profile menu's entries that apply now (they follow the selection too)."""
        usable = {value for value, _, _ in presentation.profile_actions(self.vm.state())}
        for value, action in self.profile_actions.items():
            action.setEnabled(value in usable)

    def _draw_follow(self) -> None:
        self.follow_button.blockSignals(True)
        self.follow_button.setChecked(self.vm.state().follow)
        self.follow_button.blockSignals(False)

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
        tone = {2: Tone.BAD, 1: Tone.WARNING}.get(worst, Tone.NEUTRAL)
        self.problem_count.setStyleSheet(text_style(tone, bold=True))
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
                    item.setToolTip(0, presentation.problem_tip(problem))
                    colour = tone_colour(presentation.LEVEL_TONES[problem.level])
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
        self.shown.addItem(presentation.LIVE_RUN, None)
        for run in state.runs:
            self.shown.addItem(presentation.run_choice(run), run.run_id)
        index = self.shown.findData(state.viewing) if state.viewing is not None else 0
        self.shown.setCurrentIndex(max(index, 0))
        self.shown.blockSignals(False)

    def _draw_sections(self, rows: Sequence[StepRow]) -> None:
        """The details as a table: each step (its title), its sections, their fields (name, value, where from); the
        choices of the selected checkouts on the rows of the values they change. Drawn again in place when only the
        values changed: a field being typed in keeps its text and its focus."""
        sections = presentation.selection_sections(rows)
        form = self._form()
        inline = form is not None and form.place is FormPlace.ROWS
        shared = form.fields if form is not None and form.place is FormPlace.GROUP else ()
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
            QTreeWidgetItem(self.details, [presentation.SELECT_A_STEP]).setFirstColumnSpanned(True)
            return
        if form is not None and shared:
            head = QTreeWidgetItem(self.details, [presentation.choices_title(form)])
            head.setFirstColumnSpanned(True)
            _bold(head, 0)
            for choice in shared:
                self._place_editor(QTreeWidgetItem(head, [choice.value]), choice)
        for title, secs in sections:
            step = QTreeWidgetItem(self.details, [title])
            step.setData(0, LINE_ROLE, title)
            step.setFirstColumnSpanned(True)
            _bold(step, 0)
            for section in secs:
                head = QTreeWidgetItem(step, [section.title])
                head.setFirstColumnSpanned(True)
                head.setForeground(0, QBrush(tone_colour(Tone.MUTED)))
                for f in section.fields:
                    item = QTreeWidgetItem(head)
                    _fill_field(item, f)
                    self._details_items.append((item, f))
                    if inline and form is not None and f.choice is not None and f.choice in form.fields:
                        self._place_editor(item, f.choice)
        self.details.expandAll()

    def _place_editor(self, item: QTreeWidgetItem, choice: ChoiceField) -> None:
        """A choice's editor in the value cell of ``item`` (in a holder of the row: the editor outlives the row)."""
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        editor = self._editors[choice]
        row.addWidget(editor)
        if choice in (ChoiceField.DEPTH, ChoiceField.MODE):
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
        for row in (self.configuration_row, self.action_row):
            while (item := row.takeAt(0)) is not None:
                widget = item.widget()
                if widget is not None:  # detached at once: only the buttons of the selected step are left
                    widget.setParent(None)
                    widget.deleteLater()
        self.open_button = None
        rows = self._rows()
        self._draw_sections(rows)
        if not rows:
            self.choices.hide()
            return
        self._draw_configurations()
        self._add_action(presentation.RETRY, presentation.retry_tip(rows), self._retry)
        for action in presentation.common_extras(rows):
            self._add_action(presentation.action_label(action), action.description, self._extra_slot(action.name))
        if len(self.selected) == 1:
            self._add_open_button(self.vm.places(self.selected[0]))
        self._draw_choices(rows)

    def _draw_configurations(self) -> None:
        """A toggle per configuration of the selected steps, before the actions they apply to."""
        form = self.vm.configurations_form(*self.selected)
        if form is None:
            return
        self.configuration_row.addWidget(QLabel(presentation.CONFIGURATIONS))
        for configuration in form.options:
            box = QCheckBox(configuration.name)
            box.setObjectName(f"configuration-{configuration.name}")
            box.setToolTip(presentation.configuration_tip(configuration))
            box.setChecked(configuration in form.on)
            box.setEnabled(form.enabled)
            box.toggled.connect(self._configuration_slot(configuration))
            self.configuration_row.addWidget(box)
        self.configuration_row.addStretch(1)

    def _configuration_slot(self, configuration: Configuration) -> Callable[[bool], None]:
        return lambda on: self.vm.set_configuration(configuration, on)

    def _draw_choices(self, rows: tuple[StepRow, ...]) -> None:
        form = self._form()
        self.choices.setVisible(form is not None)
        if form is None:
            return
        self.choices.setEnabled(form.enabled)
        for editor in self._editors.values():
            editor.setEnabled(form.enabled)
        own = ChoiceField.PATH in form.fields
        self.step_path.setVisible(own)
        self.step_path_button.setVisible(own)
        self.step_workspace.setVisible(own)
        self.step_workspace.blockSignals(True)
        self.step_workspace.setChecked(form.workspace)
        self.step_workspace.blockSignals(False)
        for choice, text in self._texts.items():
            text.setPlaceholderText(presentation.choice_placeholder(rows, choice))
        for choice, box in ((ChoiceField.MODE, self.step_mode), (ChoiceField.DEPTH, self.step_depth)):
            _fill(box, presentation.choice_options(form, rows, choice), form.current(choice))
        if self._choices_for != form.keys:
            self._choices_for = form.keys
            for choice, text in self._texts.items():
                text.setText(form.text(choice))
        if self._refs_shown != form.refs:  # also when the checkouts were read again after the selection
            self._refs_shown = form.refs
            self.step_ref.setCompleter(QCompleter(list(form.refs), self.step_ref))

    def _form(self) -> ChoicesForm | None:
        return self.vm.choices_form(*self.selected)

    def _rows(self) -> tuple[StepRow, ...]:
        state = self.vm.state()
        return tuple(state.row(k) for k in self.selected)

    def _add_action(self, label: str, tooltip: str, slot: Callable[[], None]) -> None:
        button = QPushButton(label)
        button.setToolTip(tooltip)
        button.setEnabled(not self.vm.running and not self.vm.state().read_only)
        button.clicked.connect(slot)
        self.action_row.addWidget(button)

    def _add_open_button(self, places: tuple[Place, ...]) -> None:
        """Open ▾: each folder of the step, in the tools that can open it, or its path copied."""
        if not places:
            return
        button = QToolButton()
        button.setText(presentation.OPEN_MENU)
        button.setToolTip(presentation.OPEN_TIP)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(button)
        self.fill_places_menu(menu, places)
        button.setMenu(menu)
        self.open_button = button
        self.action_row.addWidget(button)

    def _draw_folders_menu(self) -> None:
        self.fill_places_menu(self.folders_menu, self.vm.project_places())

    def fill_places_menu(self, menu: QMenu, places: tuple[Place, ...]) -> None:
        """A submenu per place: its tools, then Copy the path."""
        menu.clear()
        for place in places:
            sub = menu.addMenu(presentation.place_line(place))
            for tool in place.tools:
                action = sub.addAction(presentation.TOOL_LABELS[tool])
                action.triggered.connect(lambda _=False, t=tool, p=place: self._show(self.vm.open_place(t, p)))
            copy = sub.addAction(presentation.COPY_PATH)
            copy.triggered.connect(lambda _=False, p=place: self._copy_path(p.path))

    def _copy_path(self, path: Path) -> None:
        QApplication.clipboard().setText(str(path))
        self.statusBar().showMessage(presentation.copied(path), 5000)

    def _copy_report(self) -> None:
        made = self.vm.report()
        if made.value is None:
            self._show(Refused(made.diagnostics))
            return
        QApplication.clipboard().setText(made.value)
        self.statusBar().showMessage(presentation.REPORT_COPIED, 5000)

    def _save_report(self) -> None:
        name = presentation.report_file(self.session.recipe.name, self.vm.state().run)
        path = self.ask_report_file(Path.home() / name)
        if path is not None:
            self._show(self.vm.save_report(path))

    def ask_report_file(self, proposed: Path) -> Path | None:
        """Where the report goes; ``None``: cancelled. (A method: the tests answer it.)"""
        file, _ = QFileDialog.getSaveFileName(
            self, presentation.SAVE_MARKDOWN_TITLE, str(proposed), presentation.MARKDOWN_FILES
        )
        return Path(file) if file else None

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
        error.setForeground(QBrush(colour(palette.RED)))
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
                QMessageBox.warning(self, presentation.APP, "\n".join(presentation.diagnostic_lines(diagnostics)))
            case Confirm(question=question, go=go):
                answer = QMessageBox.question(
                    self, presentation.APP, question, defaultButton=QMessageBox.StandardButton.No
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
        if name != current and not self._leave(presentation.switching_to(name)):
            self.profile.blockSignals(True)  # stay: the picker back on the current profile
            self.profile.setCurrentText(current)
            self.profile.blockSignals(False)
            return
        self._show(self.vm.preview(name))

    def _picked(self, choice: ChoiceField, option: Option) -> None:
        request = self.vm.pick_choice(choice, option, *self.selected)
        if request is not None:
            self._show(request)

    def _reset_choices(self, reset: Reset, *, every: bool) -> None:
        keys = self.vm.checkout_keys() if every else self.selected
        self._show(self.vm.reset_choices(reset, *keys))
        self._choices_for = None  # the text fields filled again

    def _workspace_toggled(self, on: bool) -> None:
        self._show(self.vm.set_checkout_workspace(on, *self.selected))
        self._choices_for = None  # the folder field filled again: one's own checkout is no longer chosen

    def _typed(self, choice: ChoiceField) -> None:
        """Enter, or the editor left: the value typed applied (the view-model knows when it changed)."""
        request = self.vm.type_choice(choice, self._texts[choice].text(), *self.selected)
        if request is not None:
            self._show(request)
        self._mark_pending()

    def _mark_pending(self) -> None:
        """A value typed and not applied yet: marked, until Enter or the field is left."""
        form = self._form()
        for choice, text in self._texts.items():
            pending = form is not None and form.pending(choice, text.text())
            text.setStyleSheet(border_style(palette.ORANGE) if pending else "")
            text.setToolTip(presentation.PENDING_TIP if pending else "")

    def _choose_path(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, presentation.FOLDER_DIALOG, self.step_path.text() or str(Path.home())
        )
        if folder:
            self.step_path.setText(folder)
            self._typed(ChoiceField.PATH)

    def _profile_action(self, action: presentation.ProfileAction) -> None:
        match action:
            case presentation.ProfileAction.SAVE:
                self._show(self.vm.overwrite_profile())
            case (
                presentation.ProfileAction.SAVE_AS
                | presentation.ProfileAction.DUPLICATE
                | (presentation.ProfileAction.RENAME)
            ):
                name = self.ask_profile_name(presentation.NAME_PROMPTS[action])
                if name:
                    named = {
                        presentation.ProfileAction.SAVE_AS: self.vm.save_profile,
                        presentation.ProfileAction.DUPLICATE: self.vm.duplicate_profile,
                        presentation.ProfileAction.RENAME: self.vm.rename_profile,
                    }[action]
                    self._show(named(name))
            case presentation.ProfileAction.EDIT | presentation.ProfileAction.NEW:
                self.open_editor(new=action is presentation.ProfileAction.NEW)
            case presentation.ProfileAction.DELETE:
                self._show(self.vm.delete_profile())
            case presentation.ProfileAction.DISCARD:
                self._show(self.vm.discard_choices())
            case _:  # pragma: no cover - mypy proves every action is matched
                assert_never(action)
        self._choices_for = None  # the text fields filled again
        self._draw_all()

    def _draw_recent_menu(self) -> None:
        self.recent_menu.clear()
        model = StartModel()
        for index, row in enumerate(model.state().recent):
            action = self.recent_menu.addAction(presentation.recent_line(row))
            action.setEnabled(row.openable)
            action.triggered.connect(lambda _=False, index=index: self.open_recent(index))

    def _draw_workspace_menu(self) -> None:
        place = self.vm.workspace_place()
        self.workspace_where.setText(presentation.workspace_where(place, self.session.workspace))
        self.move_action.setEnabled(place is not None)
        self.home_action.setEnabled(place is not None and place.linked)

    def move_workspace(self) -> None:
        """File ▸ Workspace ▸ Move to another folder…: a folder picked, the move asked."""
        folder = self.ask_workspace_folder()
        if folder is not None:
            self._show(self.vm.move_workspace(folder))

    def ask_workspace_folder(self) -> Path | None:
        """(A method: the tests answer instead.)"""
        folder = QFileDialog.getExistingDirectory(self, presentation.MOVE_WORKSPACE_DIALOG, str(Path.home()))
        return Path(folder) if folder else None

    def open_other(self) -> None:
        """File ▸ Open…: the start dialog; a project opened replaces this window."""
        if not self._may_switch():
            return
        start = StartDialog(self)
        if self.run_start(start) and start.opened is not None:
            self._switch_to(start.opened.session)

    def open_recent(self, index: int) -> None:
        """File ▸ Open recent: that project replaces this window (its problems, if it cannot be opened, said)."""
        if not self._may_switch():
            return
        model = StartModel()
        model.pick(index)
        opened = model.open_recent()
        if opened is None:
            self._show(Refused(model.state().problems))
            return
        self._switch_to(opened.session)

    def run_start(self, dialog: StartDialog) -> bool:
        """(A method: the tests drive the dialog instead.)"""
        return dialog.exec() == QDialog.DialogCode.Accepted

    def _may_switch(self) -> bool:
        refused = self.vm.may_leave()
        if refused is not None:
            self._show(refused)
            return False
        return self._leave(presentation.SWITCHING_PROJECT)

    def _switch_to(self, session: Session) -> None:
        self.successor = MainWindow(session)
        self.successor.show()
        self.close()

    def open_editor(self, *, new: bool) -> None:
        """The profile editor of the current profile (``new``: of a new one, from the selected steps)."""
        editor = ProfileEditor.open(self.vm, new=new)
        if isinstance(editor, Refused):
            self._show(editor)
            return
        self.run_editor(ProfileEditorDialog(editor, self))

    def run_editor(self, dialog: ProfileEditorDialog) -> None:
        """(A method: the tests drive the dialog instead.)"""
        dialog.exec()

    def _leave(self, leaving: str) -> bool:
        """Choices not saved in the current profile: asked what to do with them first; False: stay."""
        state = self.vm.state()
        if not state.unsaved:
            return True
        answer = self.ask_leave(presentation.leave_question(state, leaving), presentation.leave_answers(state))
        match answer:
            case None:
                return False
            case presentation.ProfileAction.DISCARD:
                self._show(self.vm.discard_choices())
                return True
            case presentation.ProfileAction.SAVE:
                done = self.vm.overwrite_profile()
            case _:
                name = self.ask_profile_name(presentation.NAME_PROMPTS[presentation.ProfileAction.SAVE_AS])
                if not name:
                    return False
                done = self.vm.save_profile(name)
        self._show(done)
        return isinstance(done, Done)

    def ask_leave(
        self, question: str, answers: tuple[tuple[presentation.ProfileAction, str], ...]
    ) -> presentation.ProfileAction | None:
        """One of ``answers``; ``None``: stay. (A method: the tests answer it.)"""
        box = QMessageBox(QMessageBox.Icon.Question, presentation.APP, question, parent=self)
        buttons = {
            action: box.addButton(
                label,
                QMessageBox.ButtonRole.DestructiveRole
                if action is presentation.ProfileAction.DISCARD
                else QMessageBox.ButtonRole.AcceptRole,
            )
            for action, label in answers
        }
        cancel = box.addButton(presentation.STAY, QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(next(iter(buttons.values())))
        box.exec()
        clicked = box.clickedButton()
        return (
            next((action for action, button in buttons.items() if button is clicked), None)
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
        name, ok = QInputDialog.getText(self, presentation.PROFILE, prompt)
        return name.strip() if ok and name.strip() else None

    def _shown_changed(self, index: int) -> None:
        run_id = self.shown.itemData(index)
        self._show(self.vm.view(run_id if isinstance(run_id, str) else None))

    def _graph_clicked(self, name: str) -> None:
        """A box of the graph clicked: its steps (those drawn) selected, as a click in the tree."""
        state = self.vm.state()
        node = state.graph.nodes[name]
        keys = tuple(k for k in node.keys if state.in_view(k))
        if not keys or keys == self.selected:
            return
        self.vm.select(*keys)
        self._draw_profile_menu()
        self.graph.show_selection(self.selected)
        self._draw_follow()
        self._draw_details()
        self._draw_log()

    def _draw_shown(self) -> None:
        """The steps the tree shows (only what runs, or every one); a group or a step id without any, hidden."""
        state = self.vm.state()
        for key, item in self._items.items():
            item.setHidden(not state.shown(key))
        for container, keys in self._containers:
            container.setHidden(not any(state.shown(k) for k in keys))
        for key, (parent, node) in self._variant_items.items():
            if key != node.keys[0]:
                continue
            alone = sum(state.shown(k) for k in node.keys) == 1
            if alone != (id(parent) in self._opened_alone):  # one variant shown: open, as a step alone
                parent.setExpanded(alone)
                self._opened_alone.symmetric_difference_update({id(parent)})
        self.only_running_button.blockSignals(True)
        self.only_running_button.setChecked(state.only_running)
        self.only_running_button.blockSignals(False)

    def _follow_toggled(self, on: bool) -> None:
        self.vm.set_follow(on)

    def _selection_changed(self, item: QTreeWidgetItem | None) -> None:
        keys = item.data(0, KEY_ROLE) if item is not None else None
        if not isinstance(keys, tuple) or keys == self.selected:  # the window's own move, or nothing new
            return
        self.vm.select(*keys)  # the user chose: the selection stays (Follow follows the run again)
        self._draw_profile_menu()
        self.graph.show_selection(self.selected)
        self._draw_follow()
        self._draw_details()
        self._draw_log()

    def _run(self) -> None:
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
        if not self._leave(presentation.QUITTING):
            event.ignore()
            return
        self.vm.stop()
        self.vm.wait(10)
        event.accept()


def run_gui(session: Session | None) -> int:
    """The main window of ``session``; none: the start dialog first (cancelled: nothing opened)."""
    own_taskbar_entry()  # before the first window
    app = QApplication.instance() or QApplication(sys.argv[:1])
    if isinstance(app, QApplication):
        use_accent(app)
    QApplication.setWindowIcon(app_icon())  # of every window and dialog
    if session is None:
        start = StartDialog()
        if start.exec() != QDialog.DialogCode.Accepted or start.opened is None:
            return 0
        session = start.opened.session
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
    colour = tone_colour(f.tone)
    item.setForeground(1, QBrush(colour) if colour is not None else QBrush())
    item.setForeground(2, QBrush(colour) if colour is not None and f.tone is Tone.CHANGED else QBrush())
    for column in (1, 2):
        font = item.font(column)
        font.setBold(f.tone is Tone.CHANGED and column == 1)
        item.setFont(column, font)


def _children(item: QTreeWidgetItem) -> list[QTreeWidgetItem]:
    return [c for c in (item.child(i) for i in range(item.childCount())) if c is not None]


def _fill(box: QComboBox, options: Sequence[tuple[str, Option]], current: Option) -> None:
    """The options of a choice box (their labels say the default and the recipe's value of the selection), the
    current one selected; the recipe's in its colour. No signal: only the user's change is a choice."""
    box.blockSignals(True)
    box.clear()
    for label, value in options:
        box.addItem(label, value)
    recipe = box.findData(RECIPE_OPTION)
    box.setItemData(recipe, QBrush(tone_colour(Tone.RECIPE)), Qt.ItemDataRole.ForegroundRole)
    box.setCurrentIndex(max(box.findData(current), 0) if current is not None else 0)
    box.blockSignals(False)
