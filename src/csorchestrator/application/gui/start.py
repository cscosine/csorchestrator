"""The start dialog: open a project when the GUI starts without one, or another one (File ▸ Open…). It draws
``StartModel.state()`` and forwards the developer's input; every rule and word is the view-model's and
``presentation``'s."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QFont
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from csorchestrator.application import presentation
from csorchestrator.application.gui.colours import text_style, tone_colour
from csorchestrator.application.gui.icon import app_icon
from csorchestrator.application.opening import Opened
from csorchestrator.application.presentation import Tone
from csorchestrator.application.start import StartModel

ICON_SIZE = 64


class StartDialog(QDialog):
    """Accepted: ``opened`` is the project opened; rejected: none."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.model = StartModel()
        self.opened: Opened | None = None
        self.setWindowTitle(presentation.START_TITLE)
        self.resize(900, 450)
        column = QVBoxLayout(self)
        heading = QLabel(presentation.START_RECENT)
        bold = QFont()
        bold.setBold(True)
        heading.setFont(bold)
        self.icon = QLabel()
        self.icon.setPixmap(app_icon().pixmap(ICON_SIZE, ICON_SIZE))
        top = QHBoxLayout()
        top.addWidget(heading, alignment=Qt.AlignmentFlag.AlignBottom)
        top.addStretch()
        top.addWidget(self.icon)
        column.addLayout(top)
        self.recent = QListWidget()
        self.recent.currentRowChanged.connect(self._picked)
        self.recent.itemDoubleClicked.connect(lambda _item: self._open_recent())
        column.addWidget(self.recent, stretch=1)
        recent_buttons = QHBoxLayout()
        self.open_button = QPushButton(presentation.START_OPEN)
        self.open_button.setToolTip(presentation.START_OPEN_TIP)
        self.open_button.clicked.connect(self._open_recent)
        self.forget_button = QPushButton(presentation.START_FORGET)
        self.forget_button.setToolTip(presentation.START_FORGET_TIP)
        self.forget_button.clicked.connect(self._forget)
        recent_buttons.addStretch()
        for button in (self.open_button, self.forget_button):
            recent_buttons.addWidget(button)
        column.addLayout(recent_buttons)

        self.workspace = QLineEdit()
        self.workspace.setPlaceholderText(presentation.START_WORKSPACE_FIELD)
        others = QHBoxLayout()
        script = QPushButton(presentation.START_SCRIPT)
        script.setToolTip(presentation.START_SCRIPT_TIP)
        script.clicked.connect(self._open_script)
        folder = QPushButton(presentation.START_FOLDER)
        folder.setToolTip(presentation.START_FOLDER_TIP)
        folder.clicked.connect(self._open_workspace)
        others.addWidget(script)
        others.addWidget(self.workspace, stretch=1)
        others.addWidget(folder)
        column.addLayout(others)
        self.problems = QLabel()
        self.problems.setWordWrap(True)
        self.problems.setStyleSheet(text_style(Tone.BAD))
        self.problems.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)  # never widens it
        column.addWidget(self.problems)
        self._draw()

    def _draw(self) -> None:
        state = self.model.state()
        self.recent.blockSignals(True)
        self.recent.clear()
        if not state.recent:
            placeholder = QListWidgetItem(presentation.START_NONE)
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.recent.addItem(placeholder)
        for row in state.recent:
            item = QListWidgetItem(presentation.recent_line(row))
            colour = tone_colour(presentation.recent_tone(row))
            if colour is not None:
                item.setForeground(QBrush(colour))
            self.recent.addItem(item)
        self.recent.setCurrentRow(state.picked if state.picked is not None else -1)
        self.recent.blockSignals(False)
        self.open_button.setEnabled(state.can_open_recent)
        self.forget_button.setEnabled(state.picked is not None)
        self.problems.setText("\n".join(presentation.diagnostic_lines(state.problems)))

    def _picked(self, row: int) -> None:
        self.model.pick(row if row >= 0 else None)
        self._draw()

    def _open_recent(self) -> None:
        if self.model.state().can_open_recent:
            self._done(self.model.open_recent())

    def _forget(self) -> None:
        self.model.forget_picked()
        self._draw()

    def _open_script(self) -> None:
        script = self.ask_script()
        if script is not None:
            text = self.workspace.text().strip()
            self._done(self.model.open_script(script, Path(text) if text else None))

    def _open_workspace(self) -> None:
        folder = self.ask_folder()
        if folder is not None:
            self._done(self.model.open_workspace(folder))

    def _done(self, opened: Opened | None) -> None:
        if opened is None:
            self._draw()
            return
        self.opened = opened
        self.accept()

    def ask_script(self) -> Path | None:
        """(A method: the tests answer it.)"""
        name, _ = QFileDialog.getOpenFileName(
            self, presentation.SCRIPT_DIALOG, str(Path.home()), presentation.SCRIPT_FILTER
        )
        return Path(name) if name else None

    def ask_folder(self) -> Path | None:
        """(A method: the tests answer it.)"""
        name = QFileDialog.getExistingDirectory(self, presentation.WORKSPACE_DIALOG, str(Path.home()))
        return Path(name) if name else None
