"""The Rich style of each tone in the TUI, and the palette as the terminal's colours and Textual's themes."""

from typing import Any

from rich.color import Color
from rich.style import Style
from rich.terminal_theme import TerminalTheme
from textual.app import App
from textual.theme import Theme

from csorchestrator.application import palette
from csorchestrator.application.presentation import Tone

STYLES = {
    Tone.NEUTRAL: Style(),
    Tone.ACTIVE: Style(color="cyan", bold=True),
    Tone.GOOD: Style(color="green"),
    Tone.BAD: Style(color="red", bold=True),
    Tone.MUTED: Style(dim=True),
    Tone.WARNING: Style(color="yellow"),
    Tone.CHANGED: Style(color="magenta", bold=True),
    Tone.RECIPE: Style(color="cyan"),
}
"""Names of the terminal's colours: ``use_palette`` says which colour each is, on a dark and on a light theme. Never
the same names as strings: a ``Static`` reads those as CSS colours."""


def _terminal(*, dark: bool) -> TerminalTheme:
    """The eight colours of a terminal, in their order: black, red, green, yellow, blue, magenta, cyan, white."""
    tones = [c.on(dark=dark) for c in (palette.RED, palette.GREEN, palette.ORANGE, palette.BLUE, palette.PURPLE)]
    names = [palette.BLACK, *tones, palette.BLUE.on(dark=dark), palette.WHITE]
    rgb = [(c.red, c.green, c.blue) for c in (Color.parse(name).get_truecolor() for name in names)]
    background, foreground = (rgb[0], rgb[-1]) if dark else (rgb[-1], rgb[0])
    return TerminalTheme(background, foreground, rgb)


def _theme(*, dark: bool) -> Theme:
    return Theme(
        name=f"csorchestrator-{'dark' if dark else 'light'}",
        primary=palette.ACCENT.on(dark=dark),
        secondary=palette.BLUE.on(dark=dark),
        accent=palette.BLUE.on(dark=dark),
        success=palette.GREEN.on(dark=dark),
        warning=palette.ORANGE.on(dark=dark),
        error=palette.RED.on(dark=dark),
        dark=dark,
    )


DARK, LIGHT = _theme(dark=True), _theme(dark=False)


def use_palette(app: App[Any]) -> None:
    """The dark theme; the light one, as every theme, is in Textual's command palette (``ctrl+p``)."""
    app.ansi_theme_dark = _terminal(dark=True)
    app.ansi_theme_light = _terminal(dark=False)
    app.register_theme(DARK)
    app.register_theme(LIGHT)
    app.theme = DARK.name
