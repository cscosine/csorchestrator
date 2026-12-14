"""The profile editor window: the recipe left, the profile's selections right, Add / Remove between them, the picked
selection's checkboxes below it; Save, Save as…, Cancel. It draws ``ProfileEditor.state()`` and forwards the
developer's input: every rule and word is the view-model's and ``presentation``'s."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from csorchestrator.application import palette, presentation
from csorchestrator.application.gui.colours import colour as colour_of
from csorchestrator.application.gui.colours import text_style, tone_colour
from csorchestrator.application.gui.flow import flow_widget
from csorchestrator.application.presentation import Tone
from csorchestrator.application.profile_editor import EditorState, ProfileEditor, ProfileLine, Toggle
from csorchestrator.application.view_model import Confirm, Discard, Done, Refused, Request, Started
from csorchestrator.domain.configuration import Configuration


class ProfileEditorDialog(QDialog):
    """Accepted: a profile saved (the main window shows it); rejected: nothing saved."""

    def __init__(self, editor: ProfileEditor, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.editor = editor
        self.resize(1000, 600)
        column = QVBoxLayout(self)
        self.title = QLabel()
        bold = QFont()
        bold.setBold(True)
        self.title.setFont(bold)
        column.addWidget(self.title)

        panes = QHBoxLayout()
        left = QVBoxLayout()
        recipe_label = QLabel(presentation.EDITOR_RECIPE)
        recipe_label.setToolTip(presentation.EDITOR_RECIPE_TIP)
        left.addWidget(recipe_label)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText(presentation.EDITOR_FILTER)
        self.filter.textChanged.connect(self._filtered)
        left.addWidget(self.filter)
        self.recipe = QListWidget()
        self.recipe.setToolTip(presentation.EDITOR_RECIPE_TIP)
        self.recipe.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.recipe.itemSelectionChanged.connect(self._left_picked)
        self.recipe.itemDoubleClicked.connect(lambda _item: self._add())
        left.addWidget(self.recipe)
        panes.addLayout(left, stretch=1)

        middle = QVBoxLayout()
        middle.addStretch()
        self.add_button = QPushButton(presentation.EDITOR_ADD)
        self.add_button.setToolTip(presentation.EDITOR_ADD_TIP)
        self.add_button.clicked.connect(self._add)
        self.remove_button = QPushButton(presentation.EDITOR_REMOVE)
        self.remove_button.setToolTip(presentation.EDITOR_REMOVE_TIP)
        self.remove_button.clicked.connect(self._remove)
        for button in (self.add_button, self.remove_button):
            button.setAutoDefault(False)
            middle.addWidget(button)
        middle.addStretch()
        panes.addLayout(middle)

        right = QVBoxLayout()
        right.addWidget(QLabel(presentation.EDITOR_PROFILE))
        self.selections = QListWidget()
        self.selections.currentRowChanged.connect(self._right_picked)
        right.addWidget(self.selections, stretch=1)
        self.form = QWidget()
        self.form_layout = QVBoxLayout(self.form)
        self.form_layout.setContentsMargins(0, 0, 0, 0)
        right.addWidget(self.form)
        panes.addLayout(right, stretch=1)
        column.addLayout(panes, stretch=1)

        self.problems = QLabel()
        self.problems.setWordWrap(True)
        self.problems.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.problems.setStyleSheet(text_style(Tone.BAD))
        column.addWidget(self.problems)
        answers = QHBoxLayout()
        self.status = QLabel()
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)  # never widens the window
        answers.addWidget(self.status, stretch=1)
        self.save_button = QPushButton(presentation.EDITOR_SAVE)
        self.save_button.clicked.connect(self._save)
        self.save_as_button = QPushButton(presentation.EDITOR_SAVE_AS)
        self.save_as_button.clicked.connect(self._save_as)
        cancel = QPushButton(presentation.EDITOR_CANCEL)
        cancel.clicked.connect(self.reject)
        for button in (self.save_button, self.save_as_button, cancel):
            button.setAutoDefault(False)
            answers.addWidget(button)
        column.addLayout(answers)
        self.boxes: list[QCheckBox] = []  # the picked selection's, as drawn last
        self._form_drawn: object = None
        self._profile_rows: tuple[ProfileLine, ...] = ()
        self._draw()

    # --- drawing ---

    def _draw(self) -> None:
        state = self.editor.state()
        self.setWindowTitle(presentation.editor_title(state))
        self.title.setText(presentation.editor_title(state))
        _fill(
            self.recipe,
            [
                (
                    line.target,
                    presentation.recipe_line_text(line),
                    tone_colour(presentation.recipe_line_tone(line)),
                    line.highlighted,
                    line.target is not None,
                )
                for line in state.recipe
            ],
        )
        self.recipe.blockSignals(True)
        for i in range(self.recipe.count()):
            item = self.recipe.item(i)
            wanted = item.data(Qt.ItemDataRole.UserRole) in state.left
            if item.isSelected() != wanted:
                item.setSelected(wanted)
        self.recipe.blockSignals(False)
        self._profile_rows = state.profile
        _fill(
            self.selections,
            [
                (
                    (line.selection, line.line.target if line.line is not None else None),
                    presentation.profile_line_text(state, line),
                    tone_colour(presentation.profile_line_tone(line)),
                    False,
                    True,
                )
                for line in state.profile
            ],
        )
        self.selections.blockSignals(True)
        current = next(
            (i for i, line in enumerate(state.profile) if line.line is None and line.selection == state.right), -1
        )
        if self.selections.currentRow() != current:
            self.selections.setCurrentRow(current)
        self.selections.blockSignals(False)
        if (state.right, state.form) != self._form_drawn:
            self._form_drawn = (state.right, state.form)
            self._draw_form()
        self.add_button.setEnabled(state.can_add)
        self.remove_button.setEnabled(state.can_remove)
        self.save_button.setEnabled(state.can_save)
        self.save_as_button.setEnabled(state.can_save_as)
        self.problems.setText("\n".join(presentation.diagnostic_lines(state.problems)))

    def _draw_form(self) -> None:
        state = self.editor.state()
        form = state.form
        while self.form_layout.count():
            child = self.form_layout.takeAt(0)
            widget = child.widget() if child is not None else None
            if widget is not None:
                widget.setParent(None)  # gone at once, not at the next idle moment
                widget.deleteLater()
        self.boxes = []
        if form is None:
            self.form_layout.addWidget(QLabel(presentation.EDITOR_NOTHING_PICKED))
            return
        rows: list[tuple[str, list[QCheckBox]]] = [
            (presentation.EDITOR_ACTIONS, [self._action_box(t) for t in form.actions]),
            (presentation.EDITOR_CONFIGURATIONS, [self._configuration_box(t) for t in form.configurations]),
            (presentation.EDITOR_VARIANTS, [self._variant_box(state, t) for t in form.variants]),
        ]
        for label, boxes in rows:
            if not boxes:
                continue
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(QLabel(label), alignment=Qt.AlignmentFlag.AlignTop)
            holder, flow = flow_widget()  # as many on a line as fit: never wider than the dialog
            for box in boxes:
                self.boxes.append(box)
                flow.addWidget(box)
            line.addWidget(holder, stretch=1)
            self.form_layout.addWidget(row)

    def _action_box(self, toggle: Toggle[str | None]) -> QCheckBox:
        box = QCheckBox(presentation.action_toggle(toggle.value))
        if toggle.value is None:
            box.setToolTip(presentation.EDITOR_DEFAULT_ACTION_TIP)
        box.setChecked(toggle.on)
        box.toggled.connect(lambda on, value=toggle.value: self._changed(self.editor.set_action(value, on)))
        return box

    def _configuration_box(self, toggle: Toggle[Configuration]) -> QCheckBox:
        box = QCheckBox(toggle.value.name)
        box.setChecked(toggle.on)
        box.toggled.connect(lambda on, value=toggle.value: self._changed(self.editor.set_configuration(value, on)))
        return box

    def _variant_box(self, state: EditorState, toggle: Toggle[str]) -> QCheckBox:
        box = QCheckBox(presentation.variant_toggle(state, toggle.value))
        box.setToolTip(toggle.value)
        box.setChecked(toggle.on)
        box.toggled.connect(lambda on, value=toggle.value: self._changed(self.editor.set_variant(value, on)))
        return box

    # --- the developer ---

    def _filtered(self, text: str) -> None:
        self.editor.set_filter(text)
        self._draw()

    def _left_picked(self) -> None:
        picked = sorted(self.recipe.selectedItems(), key=self.recipe.row)
        self.editor.pick_left(*(item.data(Qt.ItemDataRole.UserRole) for item in picked))
        self._draw()

    def _right_picked(self, row: int) -> None:
        """A selection, or a line under it: that selection."""
        self.editor.pick_right(self._profile_rows[row].selection if 0 <= row < len(self._profile_rows) else None)
        self._draw()

    def _add(self) -> None:
        self._show(self.editor.add())

    def _remove(self) -> None:
        self._show(self.editor.remove())

    def _changed(self, refused: Refused | None) -> None:
        if refused is not None:
            self._show(refused)
        else:
            self._draw()

    def _save(self) -> None:
        if self._show(self.editor.save()):
            self.accept()

    def _save_as(self) -> None:
        name = self.ask_name(presentation.EDITOR_NAME_PROMPT)
        if name and self._show(self.editor.save_as(name)):
            self.accept()

    def reject(self) -> None:
        """Cancel, Escape or the window closed: edits not saved are asked about first."""
        asked = self.editor.cancel()
        if asked is None or self._show(asked):
            super().reject()

    def _show(self, request: Request) -> bool:
        """Drawn again; True: done."""
        done = False
        match request:
            case Done(message=message):
                self.status.setText(message)
                done = True
            case Refused(diagnostics=diagnostics):
                QMessageBox.warning(self, presentation.APP, "\n".join(presentation.diagnostic_lines(diagnostics)))
            case Confirm(question=question, go=go):
                if self.ask_yes(question):
                    done = self._show(go())
            case Started() | Discard():  # pragma: no cover - the editor asks neither
                pass
        self._draw()
        return done

    def ask_yes(self, question: str) -> bool:
        """(A method: the tests answer it.)"""
        answer = QMessageBox.question(self, presentation.APP, question, defaultButton=QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def ask_name(self, prompt: str) -> str | None:
        """A profile name; ``None``: cancelled. (A method: the tests answer it.)"""
        name, ok = QInputDialog.getText(self, presentation.PROFILE, prompt)
        return name.strip() if ok and name.strip() else None


Row = tuple[object, str, QColor | None, bool, bool]
"""A list's row: its identity, its text, its colour, highlighted, can be picked."""


def _fill(widget: QListWidget, rows: list[Row]) -> None:
    """The rows drawn: in place when they are the same rows (the scroll and the picks stay), else anew."""
    same = widget.count() == len(rows) and all(
        widget.item(i).data(Qt.ItemDataRole.UserRole) == key for i, (key, *_) in enumerate(rows)
    )
    widget.blockSignals(True)
    if not same:
        widget.clear()
        for key, *_ in rows:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, key)
            widget.addItem(item)
    for i, (_, text, colour, highlighted, enabled) in enumerate(rows):
        item = widget.item(i)
        if item.text() != text:
            item.setText(text)
        item.setForeground(QBrush(colour) if colour is not None else QBrush())
        item.setBackground(QBrush(colour_of(palette.HIGHLIGHT)) if highlighted else QBrush())
        if not enabled:
            item.setFlags(Qt.ItemFlag.NoItemFlags)
    widget.blockSignals(False)
