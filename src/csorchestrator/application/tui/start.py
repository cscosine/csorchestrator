"""The start screen: open a project when the TUI starts without one, or another one (``ctrl+o`` in the main screen).
It draws ``StartModel.state()`` and forwards the developer's input; every rule and word is the view-model's and
``presentation``'s."""

from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Footer, Input, OptionList, Static
from textual.widgets.option_list import Option

from csorchestrator.application import presentation
from csorchestrator.application.opening import Opened
from csorchestrator.application.start import StartModel
from csorchestrator.application.tui.styles import STYLES, use_palette


class StartApp(App[Opened | None]):
    """The project opened; ``None``: quit."""

    TITLE = presentation.START_TITLE
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "quit", presentation.KEY_HELP["quit"]),
        Binding("delete", "forget", presentation.KEY_HELP["forget"]),
    ]
    DEFAULT_CSS = """
    #start { padding: 1 2; }
    #start-title { text-style: bold; }
    #recent { height: 1fr; }
    .buttons { height: auto; }
    .buttons Button { margin-right: 2; }
    #problems { color: $error; height: auto; }
    """

    def __init__(self) -> None:
        super().__init__()
        use_palette(self)
        self.model = StartModel()

    def compose(self) -> ComposeResult:
        with Vertical(id="start"):
            yield Static(Text(presentation.START_RECENT), id="start-title")
            yield OptionList(id="recent")
            with Horizontal(classes="buttons"):
                yield Button(presentation.START_OPEN, variant="primary", id="open", tooltip=presentation.START_OPEN_TIP)
                yield Button(presentation.START_FORGET, id="forget", tooltip=presentation.START_FORGET_TIP)
            yield Input(placeholder=presentation.START_SCRIPT_FIELD, id="script")
            yield Input(placeholder=presentation.START_WORKSPACE_FIELD, id="workspace")
            with Horizontal(classes="buttons"):
                yield Button(presentation.START_OPEN_SCRIPT, id="open-script", tooltip=presentation.START_SCRIPT_TIP)
                yield Button(presentation.START_OPEN_FOLDER, id="open-folder", tooltip=presentation.START_FOLDER_TIP)
            yield Static(id="problems")
        yield Footer()

    def on_mount(self) -> None:
        self._draw()
        self.query_one("#recent", OptionList).focus()

    def _draw(self) -> None:
        state = self.model.state()
        recent = self.query_one("#recent", OptionList)
        with self.prevent(OptionList.OptionHighlighted):
            recent.clear_options()
            if state.recent:
                recent.add_options(
                    Option(Text(presentation.recent_line(row), style=STYLES[presentation.recent_tone(row)]))
                    for row in state.recent
                )
            else:
                recent.add_option(Option(Text(presentation.START_NONE), disabled=True))
            recent.highlighted = state.picked
        self.query_one("#open", Button).disabled = not state.can_open_recent
        self.query_one("#forget", Button).disabled = state.picked is None
        self.query_one("#problems", Static).update(Text("\n".join(presentation.diagnostic_lines(state.problems))))

    @on(OptionList.OptionHighlighted, "#recent")
    def _picked(self, event: OptionList.OptionHighlighted) -> None:
        self.model.pick(event.option_index)
        self._draw()

    @on(OptionList.OptionSelected, "#recent")
    @on(Button.Pressed, "#open")
    def _open_recent(self) -> None:
        if self.model.state().can_open_recent:
            self._done(self.model.open_recent())

    @on(Button.Pressed, "#forget")
    def action_forget(self) -> None:
        self.model.forget_picked()
        self._draw()

    @on(Input.Submitted, "#script")
    @on(Button.Pressed, "#open-script")
    def _open_script(self) -> None:
        script = self.query_one("#script", Input).value.strip()
        workspace = self.query_one("#workspace", Input).value.strip()
        if script:
            self._done(self.model.open_script(Path(script), Path(workspace) if workspace else None))

    @on(Button.Pressed, "#open-folder")
    def _open_workspace(self) -> None:
        workspace = self.query_one("#workspace", Input).value.strip()
        if workspace:
            self._done(self.model.open_workspace(Path(workspace)))

    def _done(self, opened: Opened | None) -> None:
        if opened is None:
            self._draw()
        else:
            self.exit(opened)

    async def action_quit(self) -> None:
        self.exit(None)
