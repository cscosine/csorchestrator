"""The second question of a clean, louder than the first: the checkouts it keeps for their work found nowhere else.

One checkbox each, unticked (keeping them is the default, and Escape cancels the clean); their counts beside them;
the lists in a screen of their own (capped, scrolling), never in the question.
"""

from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Static

from csorchestrator.application import presentation
from csorchestrator.engine.clean import Kept


class DetailsScreen(ModalScreen[None]):
    """The lists of one kept checkout; Escape or Close."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "dismiss", "close")]
    DEFAULT_CSS = """
    DetailsScreen { align: center middle; }
    #lists { width: 90%; height: 80%; border: thick $secondary; padding: 0 1; background: $surface; }
    #close { margin-top: 1; }
    """

    def __init__(self, item: Kept, workspace: Path) -> None:
        super().__init__()
        self.lines = presentation.kept_details(item, workspace)

    def compose(self) -> ComposeResult:
        with Vertical(id="lists"):
            with VerticalScroll():
                yield Static(Text("\n".join(self.lines)), id="details-text")
            yield Button(presentation.CLOSE, id="close")

    @on(Button.Pressed, "#close")
    def _close(self) -> None:
        self.dismiss(None)


class DiscardScreen(ModalScreen[tuple[Path, ...] | None]):
    """The checkouts to delete too (none: all kept); ``None``: the clean cancelled."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", presentation.CANCEL_CLEAN)]
    DEFAULT_CSS = """
    DiscardScreen { align: center middle; }
    #dialog { width: 90%; height: auto; max-height: 90%; border: thick $error; padding: 1 2; background: $surface; }
    #warning { color: $error; text-style: bold; margin-bottom: 1; }
    #kept { height: auto; max-height: 20; }
    .kept { height: auto; }
    .kept Checkbox { width: 1fr; }
    #answers { height: auto; margin-top: 1; }
    #answers Button { margin-right: 2; }
    """

    def __init__(self, workspace: Path, kept: tuple[Kept, ...]) -> None:
        super().__init__()
        self.workspace = workspace
        self.kept = kept

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(Text(f"⚠ {presentation.DISCARD_WARNING}"), id="warning")
            with VerticalScroll(id="kept"):
                for i, item in enumerate(self.kept):
                    with Horizontal(classes="kept"):
                        label = f"{item.path.as_posix()}  —  {presentation.kept_counts(item)}"
                        yield Checkbox(Text(label), value=False, id=f"kept-{i}")
                        yield Button(presentation.DETAILS, id=f"details-{i}")
            with Horizontal(id="answers"):
                yield Button(presentation.KEEP_REST, variant="primary", id="keep")
                yield Button(presentation.delete_ticked(0), variant="error", id="discard", disabled=True)
                yield Button(presentation.CANCEL_CLEAN, id="cancel")

    def on_mount(self) -> None:
        self.query_one("#keep", Button).focus()

    def ticked(self) -> tuple[Path, ...]:
        return tuple(item.path for i, item in enumerate(self.kept) if self.query_one(f"#kept-{i}", Checkbox).value)

    @on(Checkbox.Changed)
    def _ticked_changed(self) -> None:
        n = len(self.ticked())
        button = self.query_one("#discard", Button)
        button.disabled = n == 0
        button.label = presentation.delete_ticked(n)

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        name = event.button.id or ""
        if name.startswith("details-"):
            self.app.push_screen(DetailsScreen(self.kept[int(name.removeprefix("details-"))], self.workspace))
        elif name == "keep":
            self.dismiss(())
        elif name == "discard":
            self.dismiss(self.ticked())
        elif name == "cancel":
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)
