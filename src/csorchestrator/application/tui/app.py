"""The terminal UI (Textual): a thin shell drawing the view-model. ``csorchestrator --recipe <script> tui``.

Left the step tree (groups of consecutive steps, step ids with their variants), right the selection (a step, a step
id with all its variants, a group): its details, retry and extras, the mode of its checkouts, and its live log. On
top the profile, run, stop, the Clean menu (the run history, the checkouts, the workspace), and the run shown: the
live one or a past one (read only). During a run the selection follows the running step, until the user selects one.

The view-model wakes the app from the run's worker by posting a message (thread-safe); the app takes the changes on
its own thread and redraws what changed.
"""

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import ClassVar, assert_never

from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.suggester import SuggestFromList
from textual.widgets import Button, Footer, Header, Input, RichLog, Select, Static, Tree
from textual.widgets.tree import TreeNode as UiNode

from csorchestrator.application import presentation
from csorchestrator.application.presentation import Tone
from csorchestrator.application.session import Session
from csorchestrator.application.tui.discard import DiscardScreen
from csorchestrator.application.view_model import (
    EVERY_FIELD,
    LOG_LINES,
    Changes,
    ChoiceField,
    Confirm,
    Discard,
    Done,
    GroupNode,
    LogLine,
    Refused,
    Request,
    RunViewModel,
    Started,
    StepRow,
    StepStatus,
    TreeNode,
)
from csorchestrator.domain.checkout import CheckoutMode
from csorchestrator.domain.diagnostic import Level
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.profile import ALL
from csorchestrator.foundation.stream import Stream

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
LIVE = "live"  # the run picker's value for the live run
AS_SET = "-"  # a mode picker's value for no mode (Textual's Select has no None value)


def _sections(rows: Sequence[StepRow]) -> RenderableType:
    """The details as tables: each step (its title), its sections, their fields (name, value, where from). Text
    only, never markup: a value may hold ``[debug]``."""
    parts: list[RenderableType] = []
    for title, sections in presentation.selection_sections(rows):
        parts.append(Text(title, style="bold"))
        table = Table(box=None, show_header=False, padding=(0, 1, 0, 0), expand=True)
        table.add_column(no_wrap=True)
        table.add_column(ratio=2)
        table.add_column(ratio=1)
        for section in sections:
            table.add_row(Text(section.title, style="dim underline"))
            for f in section.fields:
                note = STYLES[Tone.CHANGED] if f.tone is Tone.CHANGED else "dim italic"
                table.add_row(
                    Text(("  " if f.under else "") + f.name, style="dim"),
                    Text(f.value, style=STYLES[f.tone]),
                    Text(f.note, style=note),
                )
        parts.append(table)
    return Group(*parts)


def _value(option: presentation.Option) -> str:
    """A choice box's value as a Select holds it: a string."""
    if option is None:
        return AS_SET
    return option.value if isinstance(option, CheckoutMode) else str(option)


def _options(options: Sequence[tuple[str, presentation.Option]]) -> list[tuple[Text, str]]:
    """Text, never markup (``[recipe]``); the recipe's in its colour."""
    recipe = STYLES[Tone.RECIPE]
    return [
        (Text(label, style=recipe if value == presentation.RECIPE_VALUE else ""), _value(value))
        for label, value in options
    ]


def _mode_of(value: object) -> CheckoutMode | None:
    return CheckoutMode(value) if isinstance(value, str) and value != AS_SET else None


Keys = tuple[StepKey, ...]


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
            yield Static(Text(self.question), id="question")
            with Horizontal(id="answers"):
                yield Button("Yes", variant="error", id="yes")
                yield Button("No", variant="primary", id="no")

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, yes: bool) -> None:
        self.dismiss(yes)


class NameScreen(ModalScreen[str | None]):
    """A profile name; ``None``: cancelled (Escape)."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "cancel")]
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
            yield Input(placeholder="its name: letters, digits, - and _", id="name")
            with Horizontal(id="answers"):
                yield Button("OK", variant="primary", id="save")
                yield Button("Cancel", id="cancel")

    @on(Input.Submitted, "#name")
    @on(Button.Pressed, "#save")
    def _save(self) -> None:
        self.dismiss(self.query_one("#name", Input).value.strip() or None)

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class LeaveScreen(ModalScreen[str | None]):
    """Choices not saved in the current profile, before leaving it: ``save`` (one's own profile only), ``save-as``,
    ``discard``; ``None``: stay (Escape)."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "stay", "stay")]
    DEFAULT_CSS = ConfirmScreen.DEFAULT_CSS.replace("ConfirmScreen", "LeaveScreen")

    def __init__(self, question: str, *, own: bool) -> None:
        super().__init__()
        self.question = question
        self.own = own

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(Text(self.question))
            with Horizontal(id="answers"):
                if self.own:
                    yield Button("Save", variant="primary", id="save")
                yield Button("Save as…", variant="default" if self.own else "primary", id="save-as")
                yield Button("Discard", variant="error", id="discard")
                yield Button("Stay", id="stay")

    def on_mount(self) -> None:
        self.query_one("#save" if self.own else "#save-as", Button).focus()

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None if event.button.id == "stay" else event.button.id)

    def action_stay(self) -> None:
        self.dismiss(None)


class ActionButton(Button):
    """Retry (``step_action`` none) or an action of the selected steps."""

    def __init__(self, label: str, action: str | None, *, disabled: bool, tooltip: str | None = None) -> None:
        super().__init__(label, disabled=disabled, variant="warning" if action is None else "default")
        self.step_action = action
        self.tooltip = tooltip


class CsorchestratorTui(App[None]):
    TITLE = "csorchestrator"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("r", "run", "run"),
        Binding("s", "stop", "stop"),
        Binding("t", "retry", "retry selection"),
        Binding("f", "follow", "follow the run"),
        Binding("p", "problems", "problems"),
        Binding("g", "reread", "read the checkouts again"),
        Binding("q", "quit", "quit"),
    ]
    DEFAULT_CSS = """
    #bar { height: auto; padding: 0 1; }
    #bar Select { width: 28; }
    #choices { height: auto; }
    #choices Select { width: 1fr; }
    #choices-reset { height: auto; }
    #choices-reset Button { margin-right: 1; }
    #choices Input { width: 1fr; }
    Input.pending { border: tall $warning; }
    #bar #shown { width: 52; }
    #bar Button { margin-left: 1; }
    #run-line { height: auto; padding: 0 1; }
    #steps { width: 45%; border: round $primary; }
    #side { width: 55%; }
    #details-box { height: auto; max-height: 20; border: round $secondary; padding: 0 1; }
    #actions { height: auto; }
    #actions Button { margin-right: 1; }
    #log { border: round $secondary; }
    #problems-box { height: 12; border: round $warning; }
    #problems-head { height: auto; padding: 0 1; }
    #problem-count { width: 1fr; }
    #problem-filter { width: 28; }
    """

    class Changed(Message):
        """The view-model has changes to take."""

    def __init__(self, session: Session) -> None:
        super().__init__()
        self.session = session
        self.vm = RunViewModel(session, wake=self._wake)
        self.selected: Keys = ()
        self.follow = True  # the selection follows the running step, until the user selects one
        self._step_nodes: dict[StepKey, UiNode[Keys]] = {}
        self._variants: set[StepKey] = set()  # drawn under their step id
        self._groups: dict[StepKey, tuple[UiNode[Keys], GroupNode]] = {}  # each step of a group: the group's node
        self._runs_shown: tuple[str, ...] = ()
        self._profiles_shown: tuple[str, ...] = ()
        self._choices_for: Keys | None = None  # the selection the text fields were filled for
        self._details_lines: list[str] = []
        self._profile_menu: tuple[tuple[str, str], ...] = ()
        self._problems_shown: tuple[presentation.Problem, ...] | None = None
        self._options_shown: dict[str | None, list[tuple[str, presentation.Option]]] = {}

    # --- layout ---

    def compose(self) -> ComposeResult:
        profiles = [(a.profile.name, a.profile.name) for a in self.vm.state().profiles]
        yield Header()
        with Horizontal(id="bar"):
            yield Select(profiles, value=ALL.name, allow_blank=False, id="profile")
            yield Button("Run", variant="success", id="run")
            yield Button("Stop", variant="error", id="stop", disabled=True)
            yield Select([], prompt="Profile…", id="profile-menu")
            yield Select(
                [(label, value) for value, label, _ in presentation.CLEAN_CHOICES], prompt="Clean…", id="clean"
            )
            yield Select(
                [(f"{label}: every checkout", value) for value, label, _ in presentation.RESETS],
                prompt="Choices…",
                id="every-choice",
            )
            yield Select([("live run", LIVE)], value=LIVE, allow_blank=False, id="shown")
        yield Static(id="run-line")
        with Horizontal():
            yield Tree[Keys](self.session.recipe.name, id="steps")
            with Vertical(id="side"):
                with VerticalScroll(id="details-box"):
                    yield Static("select a step", id="details")
                yield Horizontal(id="actions")
                with Horizontal(id="choices"):  # the selected checkouts' choices: kept, shown for checkouts only
                    yield Select(
                        _options(presentation.mode_options(())), value=AS_SET, allow_blank=False, id="step-mode"
                    )
                    yield Select(
                        _options(presentation.depth_options(())), value=AS_SET, allow_blank=False, id="step-depth"
                    )
                with Horizontal(id="choices-text"):
                    yield Input(placeholder="ref: as set (a branch, tag or commit; Enter)", id="step-ref")
                    yield Input(placeholder="your own checkout: its absolute path (Enter)", id="step-path")
                with Horizontal(id="choices-reset"):
                    for value, label, tooltip in presentation.RESETS:
                        yield Button(label, id=f"choices-{value}", tooltip=f"{tooltip}; the selected checkouts")
                yield RichLog(id="log", max_lines=LOG_LINES, wrap=False, markup=False, highlight=False)
        with Vertical(id="problems-box"):  # every problem in view; one selected selects its step
            with Horizontal(id="problems-head"):
                yield Static(id="problem-count")
                yield Select(
                    [(label, level.value) for label, level in presentation.LEVEL_FILTERS],
                    value=Level.INFO.value,
                    allow_blank=False,
                    id="problem-filter",
                )
            yield Tree[StepKey | None]("problems", id="problems")
        yield Footer()

    def on_mount(self) -> None:
        tree = self.query_one("#steps", Tree)
        tree.show_root = False
        for item in self.vm.state().tree:
            match item:
                case GroupNode():
                    parent = tree.root.add(item.group, data=item.keys, expand=True)
                    for node in item.nodes:
                        self._add_node(parent, node)
                    for key in item.keys:
                        self._groups[key] = (parent, item)
                case TreeNode():
                    self._add_node(tree.root, item)
                case _:  # pragma: no cover - mypy proves every item is matched
                    assert_never(item)
        self._handle(self.vm.preview(ALL.name))
        first = next(iter(self._step_nodes), None)
        if first is not None:  # the cursor starts on the first step: it is the selection
            self._select(first)
        self._draw_all()

    def _add_node(self, parent: UiNode[Keys], node: TreeNode) -> None:
        """A step id: a leaf, or its variants under it."""
        if len(node.keys) == 1:
            self._step_nodes[node.keys[0]] = parent.add_leaf("", data=node.keys)
            return
        variants = parent.add(node.step_id, data=node.keys, expand=True)
        for key in node.keys:
            self._step_nodes[key] = variants.add_leaf("", data=(key,))
            self._variants.add(key)

    # --- the view-model ---

    def _wake(self) -> None:
        self.post_message(self.Changed())  # thread-safe: from the worker or from this thread

    @on(Changed)
    def _take(self) -> None:
        self._draw(self.vm.take_changes())

    def _draw(self, changes: Changes) -> None:
        followed = self._follow(changes.started)
        if changes.everything or followed:  # the whole log is drawn from the view-model: the new lines are in it
            if changes.everything:
                self._draw_all()
                return
            for key in changes.steps:
                self._draw_step(key)
            self._draw_run()
            self._draw_details()
            self._draw_log()
            self._draw_problems()
            return
        self._draw_problems()
        for key in changes.steps:
            self._draw_step(key)
        if changes.run:
            self._draw_run()
        if changes.run or set(self.selected) & changes.steps:
            self._draw_details()
        rows = self._rows()
        for row in rows:
            self._write_log(changes.lines.get(row.key, ()), presentation.log_prefix(row, rows))

    def _follow(self, started: tuple[StepKey, ...]) -> bool:
        """Following the run: select the last step that started (even when it has ended since: a fast step is still
        shown); True when the selection moved."""
        if not self.follow or self.vm.state().read_only or not started or (started[-1],) == self.selected:
            return False
        self._select(started[-1])
        return True

    def _select(self, key: StepKey) -> None:
        """Select a step from the app (following the run). The selection is set first: the highlight the cursor's move
        causes names it, and is not taken for the user's choice."""
        self.selected = (key,)
        self.query_one("#steps", Tree).move_cursor(self._step_nodes[key])

    def _draw_all(self) -> None:
        for key in self._step_nodes:
            self._draw_step(key)
        self._draw_run()
        self._draw_runs()
        self._draw_details()
        self._draw_log()
        self._draw_problems()

    def _draw_problems(self, *, force: bool = False) -> None:
        """Drawn anew only when the problems or the filter change: the panel keeps its cursor and what is open."""
        state = self.vm.state()
        found = presentation.problems(state)
        worst = max((presentation.LEVEL_RANK[p.level] for p in found), default=0)
        style = {2: STYLES[Tone.BAD], 1: STYLES[Tone.WARNING]}.get(worst, "")
        count = self.query_one("#problem-count", Static)
        count.update(Text(f"Problems: {presentation.problem_counts(found)}", style=style or "bold"))
        level = Level(str(self.query_one("#problem-filter", Select).value))
        shown = tuple(presentation.at_least(found, level))
        if not force and shown == self._problems_shown:
            return
        self._problems_shown = shown
        tree = self.query_one("#problems", Tree)
        tree.clear()
        tree.show_root = False
        for group in presentation.problem_groups(state, shown):
            parent = tree.root
            if group.title is not None:
                parent = tree.root.add(Text(group.title, style="bold"), data=None, expand=True)
            for step in group.steps:
                node = parent.add(Text(step.label), data=step.key, expand=True)
                for problem in step.problems:
                    mark = presentation.PROBLEM_MARKS[problem.level]
                    label = Text(f"{mark} {problem.message}", style=STYLES[presentation.LEVEL_TONES[problem.level]])
                    label.append(f"  {problem.source.value}" + (f" [{problem.code}]" if problem.code else ""), "dim")
                    node.add_leaf(label, data=step.key)

    def problems_text(self) -> str:
        """The panel as text: a line per group, step and problem (indented), for the tests."""
        lines: list[str] = []

        def walk(node: UiNode[StepKey | None], depth: int) -> None:
            for child in node.children:
                lines.append("  " * depth + str(child.label).split("  ")[0])
                walk(child, depth + 1)

        walk(self.query_one("#problems", Tree).root, 0)
        return "\n".join(lines)

    def _draw_step(self, key: StepKey) -> None:
        state = self.vm.state()
        row = state.row(key)
        line = presentation.row_line(row, short=key in self._variants)
        label = Text(line, style=STYLES[presentation.tone(row)])
        label.highlight_words([presentation.CHANGED_MARK], STYLES[Tone.CHANGED])
        self._step_nodes[key].set_label(label)
        if key in self._groups:
            node, group = self._groups[key]
            node.set_label(Text(presentation.group_line(group, [state.row(k) for k in group.keys]), style="bold"))

    def _draw_run(self) -> None:
        state = self.vm.state()
        run = state.run
        self.query_one("#run-line", Static).update(
            Text(presentation.view_line(run, state.viewing), style=STYLES[presentation.PHASE_TONES[run.phase]])
        )
        idle = not self.vm.running and not state.read_only
        self.query_one("#run", Button).disabled = not idle
        self.query_one("#clean", Select).disabled = not idle
        self.query_one("#every-choice", Select).disabled = not idle
        self.query_one("#profile", Select).disabled = not idle
        menu = self.query_one("#profile-menu", Select)
        menu.disabled = not idle
        entries = tuple((label, value) for value, label, _ in presentation.profile_actions(state))
        if entries != self._profile_menu:
            self._profile_menu = entries
            with menu.prevent(Select.Changed):
                menu.set_options(entries)
        self._draw_profiles()
        self.query_one("#stop", Button).disabled = not self.vm.running

    def _draw_profiles(self) -> None:
        """The profile picker: refreshed when a profile was saved, on the current one."""
        state = self.vm.state()
        names = tuple(a.profile.name for a in state.profiles)
        if names == self._profiles_shown:
            return
        first = not self._profiles_shown
        self._profiles_shown = names
        if first:
            return
        picker = self.query_one("#profile", Select)
        with picker.prevent(Select.Changed):
            picker.set_options([(n, n) for n in names])
            picker.value = state.profile if state.profile in names else ALL.name

    def _draw_runs(self) -> None:
        """The run picker: the live run, then the past ones; refreshed only when they change."""
        state = self.vm.state()
        ids = tuple(r.run_id for r in state.runs)
        if ids == self._runs_shown:
            return
        self._runs_shown = ids
        shown = self.query_one("#shown", Select)
        options = [("live run", LIVE)] + [
            (f"{r.run_id[:19]} {r.profile} {r.state.value}", r.run_id) for r in state.runs
        ]
        with shown.prevent(Select.Changed):
            shown.set_options(options)
            shown.value = state.viewing if state.viewing in ids else LIVE

    def _rows(self) -> tuple[StepRow, ...]:
        state = self.vm.state()
        return tuple(state.row(k) for k in self.selected)

    def details_text(self) -> str:
        """The details as text, a line per step title and field, as ``presentation.selection_details``."""
        return "\n".join(self._details_lines)

    def _draw_details(self) -> None:
        details = self.query_one("#details", Static)
        actions = self.query_one("#actions", Horizontal)
        actions.remove_children()
        rows = self._rows()
        self._details_lines = presentation.selection_details(rows)
        if not rows:
            details.update("select a step")
            self._draw_step_mode(rows, locked=True)
            return
        details.update(_sections(rows))
        locked = self.vm.running or self.vm.state().read_only
        what = "the step" if len(rows) == 1 else f"its {len(rows)} steps"
        buttons = [ActionButton("Retry", None, disabled=locked, tooltip=f"run {what} again, the default action")]
        buttons += [
            ActionButton(presentation.action_label(a), a.name, disabled=locked, tooltip=a.description or None)
            for a in presentation.common_extras(rows)
        ]
        actions.mount_all(buttons)
        self._draw_step_mode(rows, locked)

    def _draw_step_mode(self, rows: tuple[StepRow, ...], locked: bool) -> None:
        """The choices of the selected checkouts (mode, depth, ref; one's own path for a single one): there for
        checkouts only (kept, not drawn anew: a widget removed while it changes breaks). The text fields are filled
        when the selection changes, never while the user types."""
        shown = presentation.all_checkouts(rows)
        self.query_one("#choices", Horizontal).display = shown
        self.query_one("#choices-text", Horizontal).display = shown
        self.query_one("#choices-reset", Horizontal).display = shown
        mode, depth = self.query_one("#step-mode", Select), self.query_one("#step-depth", Select)
        ref, path = self.query_one("#step-ref", Input), self.query_one("#step-path", Input)
        resets = [self.query_one(f"#choices-{v}", Button) for v, _, _ in presentation.RESETS]
        for widget in (mode, depth, ref, path, *resets):
            widget.disabled = locked
        path.display = len({r.key.id for r in rows}) == 1
        if not shown:
            return
        for box, options, chosen in (
            (mode, presentation.mode_options(rows), presentation.chosen_mode(rows)),
            (depth, presentation.depth_options(rows), presentation.chosen_depth(rows)),
        ):
            with box.prevent(Select.Changed):
                if self._options_shown.get(box.id) != options:  # labels anew only when they change
                    self._options_shown[box.id] = options
                    box.set_options(_options(options))
                box.value = _value(chosen)
        if self._choices_for != self.selected:
            self._choices_for = self.selected
            ref.value = presentation.chosen_ref(rows)
            ref.suggester = SuggestFromList(presentation.known_refs(rows), case_sensitive=True)
            path.value = presentation.chosen_path(rows)

    def _draw_log(self) -> None:
        self.query_one("#log", RichLog).clear()
        rows = self._rows()
        for row in rows:
            self._write_log(self.vm.log(row.key), presentation.log_prefix(row, rows))

    def _write_log(self, lines: tuple[LogLine, ...], prefix: str) -> None:
        log = self.query_one("#log", RichLog)
        for line in lines:
            log.write(Text(prefix + line.text, style="red" if line.stream is Stream.STDERR else ""))

    def _handle(self, request: Request) -> None:
        match request:
            case Started():
                pass
            case Done(message=message):
                self.notify(message, markup=False)
            case Refused(diagnostics=diagnostics):
                self.notify(
                    "\n".join(presentation.diagnostic_lines(diagnostics)), severity="error", timeout=8, markup=False
                )
            case Confirm(question=question, go=go):
                self.push_screen(ConfirmScreen(question), lambda yes: self._handle(go()) if yes else None)
            case Discard(workspace=workspace, kept=kept, go=discard):
                self.call_later(  # after the question before it is gone: pushed now, it would go with it
                    self.push_screen,
                    DiscardScreen(workspace, kept),
                    lambda ticked: self._handle(discard(ticked)) if ticked is not None else None,
                )
            case _:  # pragma: no cover - mypy proves every request is matched
                assert_never(request)

    # --- the user ---

    @on(Select.Changed, "#profile")
    def _profile(self, event: Select.Changed) -> None:
        if self.vm.running or self.vm.state().read_only:
            return
        name, current = str(event.value), self.vm.state().profile or ALL.name
        if name == current:
            self._handle(self.vm.preview(name))
            return

        def stay() -> None:
            picker = self.query_one("#profile", Select)
            with picker.prevent(Select.Changed):
                picker.value = current

        self._leave_then(f"switching to profile {name}", lambda: self._handle(self.vm.preview(name)), stay)

    @on(Select.Changed, "#problem-filter")
    def _problem_filter(self) -> None:
        self._draw_problems(force=True)

    @on(Tree.NodeSelected, "#problems")
    def _problem_selected(self, event: Tree.NodeSelected[StepKey | None]) -> None:
        key = event.node.data
        if key is not None and key in self._step_nodes:
            self.query_one("#steps", Tree).move_cursor(self._step_nodes[key])

    def action_problems(self) -> None:
        box = self.query_one("#problems-box", Vertical)
        box.display = not box.display

    @on(Select.Changed, "#step-mode")
    def _step_mode(self, event: Select.Changed) -> None:
        rows = self._rows()
        if not presentation.all_checkouts(rows):
            return
        if event.value == presentation.RECIPE_VALUE:
            self._handle(self.vm.set_to_recipe({ChoiceField.MODE}, *self.selected))
        elif _mode_of(event.value) != presentation.chosen_mode(rows):
            self._handle(self.vm.set_checkout_mode(_mode_of(event.value), *self.selected))

    @on(Select.Changed, "#step-depth")
    def _step_depth(self, event: Select.Changed) -> None:
        rows = self._rows()
        if not presentation.all_checkouts(rows):
            return
        if event.value == presentation.RECIPE_VALUE:
            self._handle(self.vm.set_to_recipe({ChoiceField.DEPTH}, *self.selected))
            return
        depth = int(event.value) if isinstance(event.value, str) and event.value != AS_SET else None
        if depth != presentation.chosen_depth(rows):
            self._handle(self.vm.set_checkout_depth(depth, *self.selected))

    @on(Button.Pressed, "#choices-undo, #choices-recipe")
    def _reset_selected(self, event: Button.Pressed) -> None:
        if presentation.all_checkouts(self._rows()):
            self._reset_choices(str(event.button.id).removeprefix("choices-"), self.selected)

    @on(Select.Changed, "#every-choice")
    def _reset_every(self, event: Select.Changed) -> None:
        """A menu: what was chosen is done, then the prompt comes back."""
        if event.value is Select.NULL:  # the menu back to its prompt
            return
        event.select.clear()
        self._reset_choices(str(event.value), presentation.checkout_keys(self.vm.state().rows.values()))

    def _reset_choices(self, value: str, keys: Keys) -> None:
        if value == presentation.TO_RECIPE[0]:
            self._handle(self.vm.set_to_recipe(EVERY_FIELD, *keys))
        else:
            self._handle(self.vm.undo_choices(*keys))
        self._choices_for = None  # the text fields filled again
        self._draw_step_mode(self._rows(), locked=self.vm.running or self.vm.state().read_only)

    @on(Input.Submitted, "#step-ref")
    @on(Input.Blurred, "#step-ref")
    def _step_ref(self) -> None:
        """Enter, or the field left: the ref applied (when it changed)."""
        rows = self._rows()
        value = self.query_one("#step-ref", Input).value
        if presentation.all_checkouts(rows) and value.strip() != presentation.chosen_ref(rows):
            self._handle(self.vm.set_checkout_ref(value, *self.selected))
        self._mark_pending()

    @on(Input.Submitted, "#step-path")
    @on(Input.Blurred, "#step-path")
    def _step_path(self) -> None:
        rows = self._rows()
        value = self.query_one("#step-path", Input).value.strip()
        if presentation.all_checkouts(rows) and value != presentation.chosen_path(rows):
            self._handle(self.vm.set_checkout_path(Path(value).expanduser() if value else None, *self.selected))
        self._mark_pending()

    @on(Input.Changed, "#step-ref, #step-path")
    def _mark_pending(self) -> None:
        """A value typed and not applied yet: marked, until Enter or the field is left."""
        rows = self._rows()
        for field, chosen in (
            ("#step-ref", presentation.chosen_ref(rows)),
            ("#step-path", presentation.chosen_path(rows)),
        ):
            widget = self.query_one(field, Input)
            widget.set_class(widget.value.strip() != chosen, "pending")

    @on(Select.Changed, "#profile-menu")
    def _profile_menu_chosen(self, event: Select.Changed) -> None:
        """A menu: what was chosen is done, then the prompt comes back."""
        if event.value is Select.NULL:
            return
        event.select.clear()
        save_as = "Save the profile and the choices made here, as a new profile named:"
        match str(event.value):
            case "save":
                self._handle(self.vm.overwrite_profile())
            case "save-as":
                self._ask_name(save_as, self.vm.save_profile)
            case "duplicate":
                self._ask_name("A copy of the profile, as it is saved, named:", self.vm.duplicate_profile)
            case "rename":
                self._ask_name("The new name of the profile:", self.vm.rename_profile)
            case "delete":
                self._handle(self.vm.delete_profile())
            case "discard":
                self._handle(self.vm.discard_choices())
        self._choices_for = None

    def _ask_name(self, prompt: str, then: Callable[[str], Request], after: Callable[[], None] | None = None) -> None:
        def named(name: str | None) -> None:
            if name is None:
                return
            request = then(name)
            self._handle(request)
            if after is not None and isinstance(request, Done):
                after()

        self.push_screen(NameScreen(prompt), named)

    def _leave_then(self, leaving: str, after: Callable[[], None], stay: Callable[[], None]) -> None:
        """Choices not saved in the current profile: asked what to do with them, then ``after`` (or ``stay``)."""
        state = self.vm.state()
        if not state.unsaved:
            after()
            return

        def answered(answer: str | None) -> None:
            match answer:
                case "discard":
                    self._handle(self.vm.discard_choices())
                    after()
                case "save":
                    done = self.vm.overwrite_profile()
                    self._handle(done)
                    (after if isinstance(done, Done) else stay)()
                case "save-as":
                    prompt = "Save the profile and the choices made here, as a new profile named:"
                    self.call_later(self._ask_name, prompt, self.vm.save_profile, after)
                case _:
                    stay()

        self.push_screen(LeaveScreen(presentation.leave_question(state, leaving), own=state.own), answered)

    @on(Select.Changed, "#shown")
    def _shown(self, event: Select.Changed) -> None:
        self._handle(self.vm.view(None if event.value == LIVE else str(event.value)))

    @on(Tree.NodeHighlighted, "#steps")
    def _highlighted(self, event: Tree.NodeHighlighted[Keys]) -> None:
        keys = event.node.data
        if keys is None or keys == self.selected:  # the app's own move, or nothing new
            return
        self.follow = False  # the user chose: the selection stays (f follows the run again)
        self.selected = keys
        self._draw_details()
        self._draw_log()

    @on(Button.Pressed, "#run")
    def action_run(self) -> None:
        self.follow = True
        self._handle(self.vm.run(str(self.query_one("#profile", Select).value)))

    @on(Button.Pressed, "#stop")
    def action_stop(self) -> None:
        self.vm.stop()

    def on_app_focus(self, _: events.AppFocus) -> None:
        """The terminal got the focus (where it says so): the checkouts read again."""
        self.vm.refresh_checkouts(background=True)

    def action_reread(self) -> None:
        self.vm.refresh_checkouts(background=True)

    def action_follow(self) -> None:
        self.follow = True
        running = [k for k, r in self.vm.state().rows.items() if r.status is StepStatus.RUNNING]
        if running:
            self._select(running[0])
            self._draw_details()
            self._draw_log()

    @on(Select.Changed, "#clean")
    def _clean(self, event: Select.Changed) -> None:
        """A menu: what was chosen is done, then the prompt comes back."""
        if event.value is Select.NULL:  # the menu back to its prompt
            return
        event.select.clear()
        area = next((area for value, _, area in presentation.CLEAN_CHOICES if value == event.value), None)
        self._handle(self.vm.clean_workspace(area) if area is not None else self.vm.clean_history())

    def action_retry(self) -> None:
        if self.selected:  # the selection stays: its log shows the retry
            self._handle(self.vm.retry(*self.selected))

    @on(Button.Pressed, "ActionButton")
    def _action(self, event: Button.Pressed) -> None:
        assert isinstance(event.button, ActionButton)
        if event.button.step_action is None:
            self.action_retry()
        else:
            self._handle(self.vm.extra(event.button.step_action, *self.selected))

    async def action_quit(self) -> None:
        """Choices not saved: asked what to do with them first. A run going on is stopped first: no process is left
        behind."""
        self._leave_then("quitting", self._quit, lambda: None)

    def _quit(self) -> None:
        self.vm.stop()
        self.vm.wait(10)
        self.exit()


def run_tui(session: Session) -> int:
    CsorchestratorTui(session).run()
    return 0
