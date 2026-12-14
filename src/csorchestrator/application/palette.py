"""csorchestrator's colours, for both shells: the accent, a lighter blue of the cscosine logo's hue, and a colour per
tone. Plain values: each shell makes its toolkit's from them, and nothing else in a shell is a colour of its own."""

from dataclasses import dataclass

from csorchestrator.application.presentation import Tone


@dataclass(frozen=True)
class Colour:
    """``#rrggbb``, read on a light background and on a dark one."""

    on_light: str
    on_dark: str

    def on(self, *, dark: bool) -> str:
        return self.on_dark if dark else self.on_light


ACCENT = Colour("#17699A", "#2A7199")
"""A background, its text ``ON_ACCENT``: what is selected."""
ON_ACCENT = "#FFFFFF"
HIGHLIGHT = Colour("#D3E6F1", "#153F58")
"""A background behind the usual text: what corresponds to the selection, elsewhere."""

BLUE = Colour("#17699A", "#6DB5DD")
RED = Colour("#B83227", "#F1857A")
GREEN = Colour("#23774A", "#6CC795")
ORANGE = Colour("#9A5B00", "#E9AC4B")
PURPLE = Colour("#80409C", "#CB9BE0")
GREY = Colour("#6B6B6B", "#A3A3A3")

BLACK, WHITE = "#1E1E1E", "#F2F2F2"
"""A terminal's own, the dark and the light background."""

TONES: dict[Tone, Colour | None] = {
    Tone.NEUTRAL: None,  # the text's own
    Tone.ACTIVE: BLUE,
    Tone.GOOD: GREEN,
    Tone.BAD: RED,
    Tone.MUTED: GREY,
    Tone.WARNING: ORANGE,
    Tone.CHANGED: PURPLE,
    Tone.RECIPE: BLUE,
}
