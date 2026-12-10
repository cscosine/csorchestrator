"""The small questions of the TUI: yes or no, a name, the workspace's new folder, a path to copy."""

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static

from csorchestrator.application import presentation
from csorchestrator.application.view_model import Place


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


@dataclass(frozen=True)
class MoveTo:
    """Where the workspace goes: a folder, or ``None``: back in the project folder."""

    folder: Path | None


class WorkspaceScreen(ModalScreen[MoveTo | None]):
    """Where the workspace is, and where it goes; ``None``: cancelled (Escape)."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", presentation.KEY_HELP["cancel"])]
    DEFAULT_CSS = """
    WorkspaceScreen { align: center middle; }
    #dialog { width: 80; height: auto; border: thick $warning; padding: 1 2; background: $surface; }
    #answers { height: auto; margin-top: 1; }
    #answers Button { margin-right: 2; }
    """

    def __init__(self, where: str, *, home: bool) -> None:
        super().__init__()
        self.where = where
        self.home = home

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(Text(self.where), id="where")
            yield Static(Text(presentation.MOVE_PROMPT))
            yield Input(id="folder")
            with Horizontal(id="answers"):
                yield Button(presentation.MOVE_THERE, variant="error", id="there")
                yield Button(presentation.WORKSPACE_HOME, id="home", disabled=not self.home)
                yield Button(presentation.CANCEL, id="cancel")

    @on(Input.Submitted, "#folder")
    @on(Button.Pressed, "#there")
    def _there(self) -> None:
        typed = self.query_one("#folder", Input).value.strip()
        if typed:
            self.dismiss(MoveTo(Path(typed).expanduser()))

    @on(Button.Pressed, "#home")
    def _home(self) -> None:
        self.dismiss(MoveTo(None))

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class PlacesScreen(ModalScreen[Path | None]):
    """The folders of the project and of the selected step: the one picked (Enter) is the path to copy; ``None``:
    cancelled (Escape)."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", presentation.KEY_HELP["cancel"])]
    DEFAULT_CSS = """
    PlacesScreen { align: center middle; }
    #dialog { width: 90%; max-width: 120; height: auto; border: thick $primary; padding: 1 2; background: $surface; }
    #places { height: auto; max-height: 20; }
    """

    def __init__(self, places: tuple[Place, ...]) -> None:
        super().__init__()
        self.places = places

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(Text(presentation.COPY_MENU))
            yield OptionList(*(presentation.place_line(p) for p in self.places), id="places")

    @on(OptionList.OptionSelected, "#places")
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.places[event.option_index].path)

    def action_cancel(self) -> None:
        self.dismiss(None)
