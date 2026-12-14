"""The palette in Qt's types, on the desktop's light or dark background."""

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from csorchestrator.application import palette
from csorchestrator.application.presentation import Tone


def _dark() -> bool:
    return QApplication.palette().color(QPalette.ColorRole.Base).lightness() < 128


def colour(of: palette.Colour) -> QColor:
    return QColor(of.on(dark=_dark()))


def tone_colour(tone: Tone) -> QColor | None:
    """``None``: the text's own colour."""
    of = palette.TONES[tone]
    return colour(of) if of is not None else None


def text_style(tone: Tone, *, bold: bool = False) -> str:
    """A style sheet for a label or a button; empty for the text's own colour."""
    found = tone_colour(tone)
    if found is None:
        return ""
    return f"color: {found.name()};" + (" font-weight: bold;" if bold else "")


def border_style(of: palette.Colour) -> str:
    return f"border-width: 2px; border-style: solid; border-color: {colour(of).name()};"


def use_accent(app: QApplication) -> None:
    """What is selected, in every widget, in the accent; every other colour stays the desktop's."""
    colours = app.palette()
    colours.setColor(QPalette.ColorRole.Highlight, colour(palette.ACCENT))
    colours.setColor(QPalette.ColorRole.HighlightedText, QColor(palette.ON_ACCENT))
    app.setPalette(colours)
