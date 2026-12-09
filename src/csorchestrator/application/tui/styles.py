"""The Rich style of each tone in the TUI."""

from csorchestrator.application.presentation import Tone

STYLES = {
    Tone.NEUTRAL: "",
    Tone.ACTIVE: "bold cyan",
    Tone.GOOD: "green",
    Tone.BAD: "bold red",
    Tone.MUTED: "dim",
    Tone.WARNING: "yellow",
    Tone.CHANGED: "bold magenta",
    Tone.RECIPE: "cyan",
}
