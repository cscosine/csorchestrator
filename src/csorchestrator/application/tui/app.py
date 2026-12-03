"""The terminal UI (Textual): a thin shell drawing the view-model. ``csorchestrator --recipe <script> tui``.

Left the step tree, right the selected step's details, its retry and extras, and its live log; on top the profile,
run and stop. The view-model wakes the app from the run's worker by posting a message (thread-safe); the app takes
the changes on its own thread and redraws what changed.
"""

from typing import ClassVar, assert_never

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Footer, Header, RichLog, Select, Static, Tree
from textual.widgets.tree import TreeNode as UiNode

from csorchestrator.application import presentation
from csorchestrator.application.presentation import Tone
from csorchestrator.application.session import Session
from csorchestrator.application.view_model import (
    LOG_LINES,
    Changes,
    Confirm,
    Done,
    LogLine,
    Refused,
    Request,
    RunViewModel,
    Started,
)
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.profile import ALL
from csorchestrator.foundation.stream import Stream

STYLES = {Tone.NEUTRAL: "", Tone.ACTIVE: "bold cyan", Tone.GOOD: "green", Tone.BAD: "bold red", Tone.MUTED: "dim"}


class ConfirmScreen(ModalScreen[bool]):
    """A yes / no question; no by default (Escape)."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "answer(False)", "no")]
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
            yield Static(self.question, id="question")
            with Horizontal(id="answers"):
                yield Button("Yes", variant="error", id="yes")
                yield Button("No", variant="primary", id="no")

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, yes: bool) -> None:
        self.dismiss(yes)


class ActionButton(Button):
    """Retry (``action`` none) or an action of the selected step."""

    def __init__(self, label: str, action: str | None, *, disabled: bool, tooltip: str | None = None) -> None:
        super().__init__(label, disabled=disabled, variant="warning" if action is None else "default")
        self.step_action = action
        self.tooltip = tooltip


class CsorchestratorTui(App[None]):
    TITLE = "csorchestrator"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("r", "run", "run"),
        Binding("s", "stop", "stop"),
        Binding("t", "retry", "retry step"),
        Binding("q", "quit", "quit"),
    ]
    DEFAULT_CSS = """
    #bar { height: auto; padding: 0 1; }
    #bar Select { width: 32; }
    #bar Button { margin-left: 1; }
    #run-line { height: auto; padding: 0 1; }
    #steps { width: 45%; border: round $primary; }
    #side { width: 55%; }
    #details { height: auto; max-height: 12; border: round $secondary; padding: 0 1; }
    #actions { height: auto; }
    #actions Button { margin-right: 1; }
    #log { border: round $secondary; }
    """

    class Changed(Message):
        """The view-model has changes to take."""

    def __init__(self, session: Session) -> None:
        super().__init__()
        self.session = session
        self.vm = RunViewModel(session, wake=self._wake)
        self.selected: StepKey | None = None
        self._step_nodes: dict[StepKey, UiNode[StepKey]] = {}
        self._variants: set[StepKey] = set()  # drawn under their step id

    # --- layout ---

    def compose(self) -> ComposeResult:
        profiles = [(a.profile.name, a.profile.name) for a in self.vm.state().profiles]
        yield Header()
        with Horizontal(id="bar"):
            yield Select(profiles, value=ALL.name, allow_blank=False, id="profile")
            yield Button("Run", variant="success", id="run")
            yield Button("Stop", variant="error", id="stop", disabled=True)
            yield Button("Clean history", id="clean")
        yield Static(id="run-line")
        with Horizontal():
            yield Tree[StepKey](self.session.recipe.name, id="steps")
            with Vertical(id="side"):
                yield Static("select a step", id="details")
                yield Horizontal(id="actions")
                yield RichLog(id="log", max_lines=LOG_LINES, wrap=False, markup=False, highlight=False)
        yield Footer()

    def on_mount(self) -> None:
        tree = self.query_one("#steps", Tree)
        tree.show_root = False
        state = self.vm.state()
        for node in state.tree:
            if len(node.keys) == 1:
                self._step_nodes[node.keys[0]] = tree.root.add_leaf("", data=node.keys[0])
            else:
                parent = tree.root.add(node.step_id, expand=True)
                for key in node.keys:
                    self._step_nodes[key] = parent.add_leaf("", data=key)
                    self._variants.add(key)
        self._handle(self.vm.preview(ALL.name))
        self._draw_all()

    # --- the view-model ---

    def _wake(self) -> None:
        self.post_message(self.Changed())  # thread-safe: from the worker or from this thread

    @on(Changed)
    def _take(self) -> None:
        self._draw(self.vm.take_changes())

    def _draw(self, changes: Changes) -> None:
        if changes.everything:  # the whole log is drawn from the view-model: the new lines are in it
            self._draw_all()
            return
        for key in changes.steps:
            self._draw_step(key)
        if changes.run:
            self._draw_run()
        if changes.run or self.selected in changes.steps:
            self._draw_details()
        if self.selected is not None:
            self._write_log(changes.lines.get(self.selected, ()))

    def _draw_all(self) -> None:
        for key in self._step_nodes:
            self._draw_step(key)
        self._draw_run()
        self._draw_details()
        self._draw_log()

    def _draw_step(self, key: StepKey) -> None:
        row = self.vm.state().row(key)
        line = presentation.row_line(row, short=key in self._variants)
        self._step_nodes[key].set_label(Text(line, style=STYLES[presentation.tone(row)]))

    def _draw_run(self) -> None:
        run = self.vm.state().run
        lines = [presentation.run_line(run)]
        lines += presentation.diagnostic_lines((*run.diagnostics, *run.notices))
        self.query_one("#run-line", Static).update(
            Text("\n".join(lines), style=STYLES[presentation.PHASE_TONES[run.phase]])
        )
        self.query_one("#run", Button).disabled = run.phase.active
        self.query_one("#stop", Button).disabled = not run.phase.active
        self.query_one("#clean", Button).disabled = run.phase.active

    def _draw_details(self) -> None:
        details = self.query_one("#details", Static)
        actions = self.query_one("#actions", Horizontal)
        actions.remove_children()
        if self.selected is None:
            details.update("select a step")
            return
        row = self.vm.state().row(self.selected)
        details.update("\n".join(presentation.step_details(row)))
        running = self.vm.running
        buttons = [ActionButton("Retry", None, disabled=running, tooltip="run the step again, its default action")]
        buttons += [
            ActionButton(presentation.action_label(a), a.name, disabled=running, tooltip=a.description or None)
            for a in row.extras
        ]
        actions.mount_all(buttons)

    def _draw_log(self) -> None:
        log = self.query_one("#log", RichLog)
        log.clear()
        if self.selected is not None:
            self._write_log(self.vm.log(self.selected))

    def _write_log(self, lines: tuple[LogLine, ...]) -> None:
        log = self.query_one("#log", RichLog)
        for line in lines:
            log.write(Text(line.text, style="red" if line.stream is Stream.STDERR else ""))

    def _handle(self, request: Request) -> None:
        match request:
            case Started():
                pass
            case Done(message=message):
                self.notify(message)
            case Refused(diagnostics=diagnostics):
                self.notify("\n".join(presentation.diagnostic_lines(diagnostics)), severity="error", timeout=8)
            case Confirm(question=question, go=go):
                self.push_screen(ConfirmScreen(question), lambda yes: self._handle(go()) if yes else None)
            case _:  # pragma: no cover - mypy proves every request is matched
                assert_never(request)

    # --- the user ---

    @on(Select.Changed, "#profile")
    def _profile(self, event: Select.Changed) -> None:
        if not self.vm.running:
            self._handle(self.vm.preview(str(event.value)))

    @on(Tree.NodeHighlighted, "#steps")
    def _highlighted(self, event: Tree.NodeHighlighted[StepKey]) -> None:
        if event.node.data is not None and event.node.data != self.selected:
            self.selected = event.node.data
            self._draw_details()
            self._draw_log()

    @on(Button.Pressed, "#run")
    def action_run(self) -> None:
        self._handle(self.vm.run(str(self.query_one("#profile", Select).value)))

    @on(Button.Pressed, "#stop")
    def action_stop(self) -> None:
        self.vm.stop()

    @on(Button.Pressed, "#clean")
    def _clean(self) -> None:
        self._handle(self.vm.clean_history())

    def action_retry(self) -> None:
        if self.selected is not None:
            self._handle(self.vm.retry(self.selected))

    @on(Button.Pressed, "ActionButton")
    def _action(self, event: Button.Pressed) -> None:
        assert isinstance(event.button, ActionButton)
        if self.selected is None:  # pragma: no cover - the buttons are there only for a selected step
            return
        if event.button.step_action is None:
            self._handle(self.vm.retry(self.selected))
        else:
            self._handle(self.vm.extra(self.selected, event.button.step_action))

    async def action_quit(self) -> None:
        """A run going on is stopped first: no process is left behind."""
        self.vm.stop()
        self.vm.wait(10)
        self.exit()


def run_tui(session: Session) -> int:
    CsorchestratorTui(session).run()
    return 0
