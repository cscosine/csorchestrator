"""The small questions of the TUI: yes or no, a name."""

from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from csorchestrator.application import presentation


class ConfirmScreen(ModalScreen[bool]):
    """A yes / no question; no by default (Escape)."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "answer(False)", presentation.NO)]
    DEFAULT_CSS = """
    ConfirmScreen { align: center middle; }
    #dialog { width: 70; height: auto; border: thick $warning; padding: 1 2; background: $surface; }
    #answers { height: auto; margin-top: 1; }
    #answers Button { margin-right: 2; }
    """

    def __init__(self, question: str) -> None:
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(Text(self.question), id="question")
            with Horizontal(id="answers"):
                yield Button(presentation.YES, variant="error", id="yes")
                yield Button(presentation.NO, variant="primary", id="no")

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, yes: bool) -> None:
        self.dismiss(yes)


class NameScreen(ModalScreen[str | None]):
    """A profile name; ``None``: cancelled (Escape)."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", presentation.KEY_HELP["cancel"])]
    DEFAULT_CSS = """
    NameScreen { align: center middle; }
    #dialog { width: 70; height: auto; border: thick $primary; padding: 1 2; background: $surface; }
    #answers { height: auto; margin-top: 1; }
    #answers Button { margin-right: 2; }
    """

    def __init__(self, prompt: str) -> None:
        super().__init__()
        self.prompt = prompt

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(Text(self.prompt))
            yield Input(placeholder=presentation.NAME_RULE, id="name")
            with Horizontal(id="answers"):
                yield Button(presentation.OK, variant="primary", id="save")
                yield Button(presentation.CANCEL, id="cancel")

    @on(Input.Submitted, "#name")
    @on(Button.Pressed, "#save")
    def _save(self) -> None:
        self.dismiss(self.query_one("#name", Input).value.strip() or None)

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)
