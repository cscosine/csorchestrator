"""The second question of a clean, louder than the first: the checkouts it keeps for their work found nowhere else.

One checkbox each, unticked (keeping them is the default); their counts beside them; the lists in a window of their
own (capped, scrolling), never in the question; the folder opened in the file manager. Ticking one and saying so
deletes it with its work.
"""

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from csorchestrator.application import presentation
from csorchestrator.application.gui.colours import text_style
from csorchestrator.application.presentation import Tone
from csorchestrator.engine.clean import Kept


class DiscardDialog(QDialog):
    """``ticked()`` after ``exec()``: the paths to delete too; rejected: nothing done at all."""

    def __init__(self, workspace: Path, kept: tuple[Kept, ...], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(presentation.DISCARD_TITLE)
        self.workspace = workspace
        self.kept = kept
        column = QVBoxLayout(self)
        warning = QLabel(f"⚠ {presentation.DISCARD_WARNING}")
        warning.setWordWrap(True)
        warning.setStyleSheet(text_style(Tone.BAD, bold=True))
        column.addWidget(warning)

        rows = QWidget()
        lines = QVBoxLayout(rows)
        self.boxes: list[QCheckBox] = []
        for item in kept:
            row = QHBoxLayout()
            box = QCheckBox(f"{item.path.as_posix()}  —  {presentation.kept_counts(item)}")
            box.setChecked(False)
            box.toggled.connect(self._ticked_changed)
            self.boxes.append(box)
            details = QPushButton(presentation.DETAILS)
            details.clicked.connect(lambda _=False, item=item: self.show_details(item))
            details.setAutoDefault(False)  # Enter answers Keep, never anything else
            folder = QPushButton(presentation.OPEN_FOLDER)
            folder.setAutoDefault(False)
            folder.clicked.connect(
                lambda _=False, item=item: QDesktopServices.openUrl(QUrl.fromLocalFile(str(workspace / item.path)))
            )
            row.addWidget(box, stretch=1)
            row.addWidget(details)
            row.addWidget(folder)
            lines.addLayout(row)
        lines.addStretch(1)
        scroll = QScrollArea()  # many checkouts: they scroll, the buttons stay
        scroll.setWidgetResizable(True)
        scroll.setWidget(rows)
        column.addWidget(scroll, stretch=1)

        buttons = QDialogButtonBox()
        self.keep = buttons.addButton(presentation.KEEP_REST, QDialogButtonBox.ButtonRole.AcceptRole)
        self.discard = buttons.addButton(presentation.delete_ticked(0), QDialogButtonBox.ButtonRole.DestructiveRole)
        self.discard.setStyleSheet(text_style(Tone.BAD, bold=True))
        self.discard.setEnabled(False)
        self.discard.setAutoDefault(False)
        buttons.addButton(presentation.CANCEL_CLEAN, QDialogButtonBox.ButtonRole.RejectRole)
        self.keep.setDefault(True)
        self.keep.setAutoDefault(True)
        self._delete = False
        self.keep.clicked.connect(self.accept)
        self.discard.clicked.connect(self._discard)
        buttons.rejected.connect(self.reject)
        column.addWidget(buttons)
        self.resize(760, min(220 + 36 * len(kept), 600))
        self.keep.setFocus()

    def ticked(self) -> tuple[Path, ...]:
        """The checkouts to delete too: none unless the user ticked them and chose to delete them."""
        if not self._delete:
            return ()
        return tuple(item.path for item, box in zip(self.kept, self.boxes, strict=True) if box.isChecked())

    def _ticked_changed(self) -> None:
        n = sum(box.isChecked() for box in self.boxes)
        self.discard.setEnabled(n > 0)
        self.discard.setText(presentation.delete_ticked(n))

    def _discard(self) -> None:
        self._delete = True
        self.accept()

    def show_details(self, item: Kept) -> QDialog:
        """The lists of one checkout, in a window of its own; returned (open) for the tests."""
        window = QDialog(self)
        window.setWindowTitle(item.path.as_posix())
        column = QVBoxLayout(window)
        text = QPlainTextEdit("\n".join(presentation.kept_details(item, self.workspace)))
        text.setReadOnly(True)
        text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        text.setFont(QFont("monospace"))
        column.addWidget(text)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(window.reject)
        column.addWidget(close)
        window.resize(700, 500)
        window.show()
        return window
