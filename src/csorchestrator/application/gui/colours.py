"""The colour of each tone in the GUI."""

from PySide6.QtGui import QColor

from csorchestrator.application.presentation import Tone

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
