"""The colours of the two shells: readable on their backgrounds, and all in ``application.palette``."""

import asyncio
import re
from pathlib import Path

import pytest
from rich.text import Text
from textual.theme import Theme
from textual.widgets import Static

import csorchestrator.application
from csorchestrator.application import palette
from csorchestrator.application.presentation import Tone
from csorchestrator.application.tui import CsorchestratorTui, styles
from tests.application.shells import smoke_session

SHELLS = Path(csorchestrator.application.__file__).parent
READABLE = 4.5
"""WCAG AA, for text of the usual size."""


def _luminance(colour: str) -> float:
    channels = (int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5))
    red, green, blue = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(one: str, other: str) -> float:
    low, high = sorted((_luminance(one), _luminance(other)))
    return (high + 0.05) / (low + 0.05)


def test_every_tone_has_its_colour() -> None:
    assert set(palette.TONES) == set(Tone)


@pytest.mark.parametrize("tone", [t for t in Tone if palette.TONES[t] is not None], ids=lambda t: t.value)
def test_a_tone_is_readable(tone: Tone) -> None:
    colour = palette.TONES[tone]
    assert colour is not None
    for dark, background in ((False, palette.WHITE), (True, palette.BLACK)):
        assert _contrast(colour.on(dark=dark), background) >= READABLE


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_the_backgrounds_leave_their_text_readable(dark: bool) -> None:
    assert _contrast(palette.ON_ACCENT, palette.ACCENT.on(dark=dark)) >= READABLE
    usual = palette.WHITE if dark else palette.BLACK
    assert _contrast(usual, palette.HIGHLIGHT.on(dark=dark)) >= READABLE
    for colour in palette.TONES.values():
        if colour is not None:
            assert _contrast(colour.on(dark=dark), palette.HIGHLIGHT.on(dark=dark)) >= 3


@pytest.mark.parametrize("theme", [styles.DARK, styles.LIGHT], ids=lambda t: t.name)
def test_the_tui_draws_a_tone_in_its_colour(tmp_path: Path, theme: Theme) -> None:
    """A style read as a CSS name would be pure red (``#ff0000``)."""

    async def drive() -> str:
        app = CsorchestratorTui(smoke_session(tmp_path))
        async with app.run_test(size=(120, 30)) as pilot:
            app.theme = theme.name
            app.query_one("#run-line", Static).update(Text("failed", style=styles.STYLES[Tone.BAD]))
            await pilot.pause()
            return app.export_screenshot()

    drawn = asyncio.run(drive()).lower()
    assert palette.RED.on(dark=theme.dark).lower() in drawn and "#ff0000" not in drawn


def test_the_shells_have_no_colour_of_their_own() -> None:
    found = [
        f"{path.relative_to(SHELLS)}: {colour}"
        for shell in ("gui", "tui")
        for path in (SHELLS / shell).rglob("*.py")
        for colour in re.findall(r"#[0-9a-fA-F]{6}\b", path.read_text(encoding="utf-8"))
    ]
    assert found == []
