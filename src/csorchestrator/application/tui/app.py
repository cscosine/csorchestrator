"""The terminal UI (Textual): a thin shell drawing the view-model. ``csorchestrator --recipe <script> tui``.

Left the step tree (groups of consecutive steps, step ids with their variants), right the selection (a step, a step
id with all its variants, a group): its details, retry and extras, the mode of its checkouts, and its live log. On
top the profile, run, stop, the Clean menu (the run history, the checkouts, the workspace), and the run shown: the
live one or a past one (read only). During a run the selection follows the running step, until the user selects one.

The view-model wakes the app from the run's worker by posting a message (thread-safe); the app takes the changes on
its own thread and redraws what changed.
"""

from collections import deque
from collections.abc import Callable, Iterable, Sequence
from enum import Enum
from pathlib import Path
from typing import ClassVar, assert_never

from rich.console import Group, RenderableType
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.suggester import SuggestFromList
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Footer, Header, Input, RichLog, Select, Static, Tree
from textual.widgets.tree import TreeNode as UiNode

from csorchestrator.application import palette, presentation
from csorchestrator.application.checkouts import ChoiceField
from csorchestrator.application.graph import common_line
from csorchestrator.application.presentation import Tone
from csorchestrator.application.profile_editor import ProfileEditor
from csorchestrator.application.session import Session
from csorchestrator.application.tui.dialogs import ConfirmScreen, MoveTo, NameScreen, PlacesScreen, WorkspaceScreen
from csorchestrator.application.tui.discard import DiscardScreen
from csorchestrator.application.tui.profile_editor import ProfileEditorScreen
from csorchestrator.application.tui.start import StartApp
from csorchestrator.application.tui.styles import STYLES, use_palette
from csorchestrator.application.view_model import (
    LOG_LINES,
    RECIPE_OPTION,
    Changes,
    ChoicesForm,
    Confirm,
    Discard,
    Done,
    GroupNode,
    LogLine,
    Option,
    ProviderPick,
    Refused,
    Request,
    Reset,
    RunViewModel,
    Started,
    StepRow,
    TreeNode,
    VariantRow,
    provider_picks,
)
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Level
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.profile import ALL
from csorchestrator.foundation.stream import Stream

LIVE = "live"  # the run picker's value for the live run
AS_SET = "-"  # a mode picker's value for no mode (Textual's Select has no None value)


NAME_WIDTH = 20
"""The column of the field names: the same in the tables and on the rows of the choices, which line up with them."""


def _sections(parts_of: Sequence[tuple[str | None, Sequence[presentation.Section]]]) -> RenderableType:
    """The details as tables: each step (its title), its sections, their fields (name, value, where from). Text
    only, never markup: a value may hold ``[debug]``."""
    parts: list[RenderableType] = []
    for title, sections in parts_of:
        if title is not None:
            parts.append(Text(title, style="bold"))
        table = Table(box=None, show_header=False, padding=(0, 1, 0, 0), expand=True)
        table.add_column(no_wrap=True, width=NAME_WIDTH - 1)
        table.add_column(ratio=2)
        table.add_column(ratio=1)
        for section in sections:
            if section.title:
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


def _id(choice: ChoiceField) -> str:
    """The editor of a choice: ``step-mode``."""
    return f"step-{choice.value}"


def _value(option: Option) -> str:
    """A choice box's value as a Select holds it: a string."""
    if option is None:
        return AS_SET
    return str(option.value) if isinstance(option, Enum) else str(option)


def _options(options: Sequence[tuple[str, Option]]) -> list[tuple[Text, str]]:
    """Text, never markup (``[recipe]``); the recipe's in its colour."""
    recipe = STYLES[Tone.RECIPE]
    return [(Text(label, style=recipe if value is RECIPE_OPTION else ""), _value(value)) for label, value in options]


def _option_of(form: ChoicesForm, choice: ChoiceField, value: object) -> Option:
    """The option a Select's value stands for."""
    return next((o for o in form.options(choice) if _value(o) == value), None)


Keys = tuple[StepKey, ...]


class LeaveScreen(ModalScreen[presentation.ProfileAction | None]):
    """Choices not saved in the current profile, before leaving it: ``save`` (one's own profile only), ``save-as``,
    ``discard``; ``None``: stay (Escape)."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "stay", presentation.KEY_HELP["stay"])]
    DEFAULT_CSS = ConfirmScreen.DEFAULT_CSS.replace("ConfirmScreen", "LeaveScreen")

    def __init__(self, question: str, answers: tuple[tuple[presentation.ProfileAction, str], ...]) -> None:
        super().__init__()
        self.question = question
        self.answers = answers

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(Text(self.question))
            with Horizontal(id="answers"):
                for i, (action, label) in enumerate(self.answers):
                    if i == 0:  # the default answer
                        yield Button(label, variant="primary", id=action.value)
                    elif action is presentation.ProfileAction.DISCARD:
                        yield Button(label, variant="error", id=action.value)
                    else:
                        yield Button(label, id=action.value)
                yield Button(presentation.STAY, id="stay")

    def on_mount(self) -> None:
        self.query_one(f"#{self.answers[0][0].value}", Button).focus()

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None if event.button.id == "stay" else presentation.ProfileAction(str(event.button.id)))

    def action_stay(self) -> None:
        self.dismiss(None)


class ActionButton(Button):
    """Retry (``step_action`` none) or an action of the selected steps."""

    def __init__(self, label: str, action: str | None, *, disabled: bool, tooltip: str | None = None) -> None:
        super().__init__(label, disabled=disabled, variant="warning" if action is None else "default", compact=True)
        self.step_action = action
        self.tooltip = tooltip


class ConfigurationBox(Checkbox):
    """A configuration the selected steps' actions run on, or not."""

    def __init__(self, configuration: Configuration, *, on: bool, disabled: bool) -> None:
        super().__init__(configuration.name, on, disabled=disabled, compact=True)
        self.configuration = configuration
        self.tooltip = presentation.configuration_tip(configuration)


class VariantBox(Checkbox):
    """A variant of the recipe: the runs build it, or not (one this host cannot run: never on)."""

    def __init__(self, row: VariantRow) -> None:
        super().__init__(row.name, row.on, disabled=not row.runs_here, compact=True)
        self.variant = row.variant
        self.tooltip = presentation.variant_tip(row)


LOCKED_WHILE_BUSY = ("run", "clean", "every-choice", "profile", "profile-menu")
"""The bar's commands disabled during a run (or while a past run is shown)."""
QUIET = frozenset({"only_running", "reread"})
"""Keys not in the footer (a checkbox on screen does it, or it is rare): in the palette (ctrl+p) all the same."""
ACTION_WIDTH = 20
SIDE_SHARE = 55  # percent: #side's width
"""The width of a column of the action buttons: as many columns as fit."""


class CsorchestratorTui(App[bool]):
    """Its result: True when the developer asked for another project (``ctrl+o``)."""

    TITLE = presentation.APP
    BINDINGS: ClassVar[list[BindingType]] = [
        *(
            Binding(key, action, presentation.KEY_HELP[action], show=action not in QUIET)
            for key, action in (
                ("r", "run"),
                ("s", "stop"),
                ("t", "retry"),
                ("f", "follow"),
                ("o", "only_running"),
                ("p", "problems"),
                ("v", "graph"),
                ("a", "variants"),
                ("n", "providers"),
                ("g", "reread"),
                ("q", "quit"),
                ("w", "move_workspace"),
                ("y", "copy_path"),
                ("ctrl+o", "open_project"),
            )
        ),
    ]
    DEFAULT_CSS = """
    #bar { height: auto; padding: 0 1; }
    #bar Select { width: 1fr; min-width: 14; }
    #bar Button { width: auto; min-width: 8; }
    #run-row { height: auto; }
    #run-line { width: 1fr; }
    #only-running { width: auto; border: none; padding: 0 1; }
    #choices { height: auto; }
    .choice-row { height: auto; }
    .choice-name { width: 20; color: $text-muted; }
    .choice-row Select, .choice-row Input { width: 2fr; }
    .choice-row Checkbox { width: auto; margin-left: 1; }
    .choice-note { width: 1fr; padding-left: 1; color: $text-muted; text-style: italic; }
    .choice-note.changed { color: $changed; text-style: bold; }
    #choices-reset { height: auto; }
    #choices-reset Button { margin-right: 1; }
    Input.pending { background: $warning 40%; }
    #bar #shown { width: 2fr; }
    #bar Button { margin-left: 1; }
    #run-line { height: auto; padding: 0 1; }
    #steps { width: 45%; border: round $primary; }
    #graph { width: 45%; border: round $primary; display: none; }
    #variants { width: 45%; border: round $primary; display: none; }
    #variants .variant-line { padding: 0 0 0 4; height: auto; }
    #providers { width: 45%; border: round $primary; display: none; }
    #side { width: 55%; }  /* SIDE_SHARE */
    #details-box { height: auto; max-height: 40%; border: round $secondary; padding: 0 1; }
    #actions { layout: grid; grid-size: 5; grid-gutter: 0 1; grid-rows: auto; height: auto; }
    #actions Button { width: 100%; }
    #configurations { height: auto; display: none; }
    #configurations .configurations { width: auto; padding: 0 1 0 0; }
    #configurations ConfigurationBox { margin-right: 1; }
    #log { border: round $secondary; }
    #problems-box { height: 20%; min-height: 6; max-height: 14; border: round $warning; }
    #problems-head { height: auto; padding: 0 1; }
    #problem-count { width: 1fr; }
    #problem-filter { width: 28; }
    """

    class Changed(Message):
        """The view-model has changes to take."""

    def get_theme_variable_defaults(self) -> dict[str, str]:
        """``$changed``: a tone Textual's themes have no name for."""
        return {"changed": palette.PURPLE.on(dark=self.current_theme.dark)}

    def __init__(self, session: Session) -> None:
        super().__init__()
        use_palette(self)
        self.session = session
        self.vm = RunViewModel(session, wake=self._wake)
        self._step_nodes: dict[StepKey, UiNode[Keys]] = {}
        self._own_moves: deque[Keys] = deque()  # the cursor moves of the app, their highlights not yet handled
        self._variants: set[StepKey] = set()  # drawn under their step id
        self._picks: tuple[ProviderPick, ...] | None = None  # those drawn in the Providers panel
        self._variant_nodes: dict[StepKey, tuple[UiNode[Keys], TreeNode]] = {}  # a variant: its step id's node
        self._built_with: frozenset[StepKey] | None = None  # the steps the tree was built with
        self._groups: dict[StepKey, tuple[UiNode[Keys], GroupNode]] = {}  # each step of a group: the group's node
        self._runs_shown: tuple[str, ...] = ()
        self._profiles_shown: tuple[str, ...] = ()
        self._choices_for: Keys | None = None  # the selection the text fields were filled for
        self._refs_shown: tuple[str, ...] | None = None
        self._details_lines: list[str] = []
        self._profile_menu: tuple[tuple[str, str], ...] = ()
        self._problems_shown: tuple[presentation.Problem, ...] | None = None
        self._options_shown: dict[str | None, list[tuple[str, Option]]] = {}
        self._graph_keys: list[Keys] = []  # the steps of each line of the graph
        self._refocus: Widget | None = None  # the widget that had the focus when a run disabled it

    # --- layout ---

    def compose(self) -> ComposeResult:
        profiles = [(a.profile.name, a.profile.name) for a in self.vm.state().profiles]
        yield Header()
        with Horizontal(id="bar"):
            yield Select(profiles, value=ALL.name, allow_blank=False, compact=True, id="profile")
            yield Button(presentation.RUN, variant="success", compact=True, id="run")
            yield Button(presentation.STOP, variant="error", compact=True, id="stop", disabled=True)
            yield Select([], prompt=presentation.menu(presentation.PROFILE), compact=True, id="profile-menu")
            yield Select(
                [(label, value) for value, label, _ in presentation.CLEAN_CHOICES],
                prompt=presentation.menu(presentation.CLEAN),
                compact=True,
                id="clean",
            )
            yield Select(
                [(presentation.every_checkout(label), reset.value) for reset, label, _ in presentation.RESETS],
                prompt=presentation.menu(presentation.CHOICES),
                compact=True,
                id="every-choice",
            )
            yield Select([(presentation.LIVE_RUN, LIVE)], value=LIVE, allow_blank=False, compact=True, id="shown")
        with Horizontal(id="run-row"):
            yield Static(id="run-line")
            yield Checkbox(presentation.ONLY_RUNNING, id="only-running", tooltip=presentation.ONLY_RUNNING_TIP)
        with Horizontal():
            yield Tree[Keys](self.session.recipe.name, id="steps")
            with VerticalScroll(id="graph"):  # the repositories in layers, instead of the tree (v)
                yield Checkbox(
                    presentation.DEPENDENCIES_ONLY, id="dependencies-only", tooltip=presentation.DEPENDENCIES_ONLY_TIP
                )
                yield Static(id="graph-common")
                yield Static(id="graph-lines")
            with VerticalScroll(id="variants"):  # the recipe's variants, instead of the tree (a)
                view = self.vm.variants_view()
                for row in view.rows if view is not None else ():
                    yield VariantBox(row)
                    yield Static(classes="variant-line")
            yield Tree[StepKey | None]("providers", id="providers")  # the providers' variants taken, inexact (n)
            with Vertical(id="side"):
                with VerticalScroll(id="details-box"):
                    yield Static(id="details-before")
                    with Vertical(id="choices"):  # a row per choice of the selected checkouts: kept, shown for them
                        for choice in ChoiceField:
                            with Horizontal(id=f"row-{choice.value}", classes="choice-row"):
                                yield Static(classes="choice-name")
                                if choice in (ChoiceField.MODE, ChoiceField.DEPTH):
                                    options = _options([("", None)])
                                    yield Select(options, value=AS_SET, allow_blank=False, compact=True, id=_id(choice))
                                else:
                                    yield Input(compact=True, id=_id(choice))
                                if choice is ChoiceField.PATH:
                                    tip = presentation.WORKSPACE_TIP
                                    yield Checkbox(
                                        presentation.WORKSPACE, compact=True, id="step-workspace", tooltip=tip
                                    )
                                yield Static(classes="choice-note")
                    yield Static(presentation.SELECT_A_STEP, id="details")
                yield Horizontal(id="configurations")
                yield Grid(id="actions")
                with Horizontal(id="choices-reset"):
                    for reset, label, tooltip in presentation.RESETS:
                        yield Button(label, id=f"choices-{reset.value}", tooltip=presentation.for_selection(tooltip))
                yield RichLog(id="log", max_lines=LOG_LINES, wrap=False, markup=False, highlight=False)
        with Vertical(id="problems-box"):  # every problem in view; one selected selects its step
            with Horizontal(id="problems-head"):
                yield Static(id="problem-count")
                yield Select(
                    [(label, level.value) for label, level in presentation.LEVEL_FILTERS],
                    value=Level.INFO.value,
                    allow_blank=False,
                    compact=True,
                    id="problem-filter",
                )
            yield Tree[StepKey | None]("problems", id="problems")
        yield Footer(compact=True)

    def on_resize(self, event: events.Resize) -> None:
        """The action buttons in as many columns as fit the side (55% of the width)."""
        side = event.size.width * SIDE_SHARE // 100
        self.query_one("#actions").styles.grid_size_columns = max(2, side // ACTION_WIDTH)

    def on_mount(self) -> None:
        self.query_one("#steps", Tree).show_root = False
        self.query_one("#steps", Tree).focus()  # the keys move in the steps from the start
        self._handle(self.vm.preview(ALL.name))
        self._draw_all()
        self._show_selection()  # the view-model's first step

    def _build_tree(self, shown: frozenset[StepKey]) -> None:
        """The step tree built anew with the steps shown (a group or a step id without any: left out); a group's
        line still counts the whole group."""
        tree = self.query_one("#steps", Tree)
        tree.clear()
        self._step_nodes.clear()
        self._groups.clear()
        self._variants.clear()
        self._variant_nodes.clear()
        self._built_with = shown
        for item in self.vm.state().tree:
            match item:
                case GroupNode():
                    nodes = [(n, only) for n in item.nodes if (only := _only(n, shown)) is not None]
                    if not nodes:
                        continue
                    parent = tree.root.add(item.group, data=item.keys, expand=True)
                    for node, only in nodes:
                        self._add_node(parent, node, only)
                    for _, only in nodes:
                        for key in only.keys:
                            self._groups[key] = (parent, item)
                case TreeNode():
                    alone = _only(item, shown)
                    if alone is not None:
                        self._add_node(tree.root, item, alone)
                case _:  # pragma: no cover - mypy proves every item is matched
                    assert_never(item)

    def _add_node(self, parent: UiNode[Keys], node: TreeNode, shown: TreeNode) -> None:
        """A step id (``shown``: its steps shown): a leaf, or its variants under it, collapsed under a line that sums
        them up (``node``: all of them)."""
        if len(shown.keys) == 1:
            self._step_nodes[shown.keys[0]] = parent.add_leaf("", data=shown.keys)
            return
        variants = parent.add(node.step_id, data=shown.keys, expand=False)
        for key in shown.keys:
            self._step_nodes[key] = variants.add_leaf("", data=(key,))
            self._variants.add(key)
            self._variant_nodes[key] = (variants, node)

    # --- the view-model ---

    def _wake(self) -> None:
        self.post_message(self.Changed())  # thread-safe: from the worker or from this thread

    @on(Changed)
    def _take(self) -> None:
        self._draw(self.vm.take_changes())

    @property
    def selected(self) -> Keys:
        return self.vm.state().selected

    @property
    def follow(self) -> bool:
        return self.vm.state().follow

    def _draw(self, changes: Changes) -> None:
        if changes.everything:  # the tree may be built again: the selection shown after it
            self._draw_all()
            if changes.selection:
                self._show_selection()
            return
        if changes.selection:
            self._show_selection()
        if (
            changes.everything or changes.selection
        ):  # the whole log is drawn from the view-model: the new lines are in it
            if changes.everything:
                self._draw_all()
                return
            self._draw_steps(changes.steps)
            self._draw_run()
            self._draw_details()
            self._draw_log()
            self._draw_problems()
            return
        self._draw_problems()
        self._draw_steps(changes.steps)
        if changes.run:
            self._draw_run()
        if changes.run or set(self.selected) & changes.steps:
            self._draw_details()
        rows = self._rows()
        for row in rows:
            self._write_log(changes.lines.get(row.key, ()), presentation.log_prefix(row, rows))

    def _show_selection(self) -> None:
        """The tree's cursor on the view-model's selection, when it is one step (the view-model's move: the highlight
        it causes names the selection, and is not taken for the user's choice)."""
        selected, tree = self.selected, self.query_one("#steps", Tree)
        if len(selected) == 1 and selected[0] in self._step_nodes:
            node = self._step_nodes[selected[0]]
            if tree.cursor_node is not node:  # a highlight comes later, as a message
                self._own_moves.append(selected)
                self._move_cursor(tree, selected[0])
        self._draw_graph()

    def _move_cursor(self, tree: Tree[Keys], key: StepKey) -> None:
        """The cursor on a step's node; a variant under its closed step id: opened first, and the tree's lines placed
        at once (Textual places them at its next refresh: a cursor moved before it would land elsewhere)."""
        parent = self._variant_nodes.get(key)
        if parent is not None and not parent[0].is_expanded:
            parent[0].expand()
            _ = tree.last_line  # builds the lines: the nodes get theirs
        tree.move_cursor(self._step_nodes[key])

    def _draw_all(self) -> None:
        state = self.vm.state()
        shown = frozenset(k for k in state.rows if state.shown(k))
        if shown != self._built_with:
            tree = self.query_one("#steps", Tree)
            with tree.prevent(Tree.NodeHighlighted):  # the cursor moved by the new tree: not the user's choice
                self._build_tree(shown)
                selected = state.selected
                if len(selected) == 1 and selected[0] in self._step_nodes:
                    self._move_cursor(tree, selected[0])
        self.query_one("#only-running", Checkbox).value = state.only_running
        self._draw_steps(self._step_nodes)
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
        count.update(Text(presentation.problems_title(found), style=style or "bold"))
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
                    label.append(presentation.problem_where(problem), "dim")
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

    def _draw_steps(self, keys: Iterable[StepKey]) -> None:
        """The nodes of these steps (those shown), then the line of each group they are in and the graph, from one
        state of the view-model."""
        state = self.vm.state()
        groups: dict[int, tuple[UiNode[Keys], GroupNode]] = {}
        parents: dict[int, tuple[UiNode[Keys], TreeNode]] = {}
        drawn = False
        for key in keys:
            if key not in self._step_nodes:  # not shown
                continue
            row = state.row(key)
            label = Text(presentation.row_line(row, short=key in self._variants), style=STYLES[presentation.tone(row)])
            label.highlight_words([presentation.CHANGED_MARK], STYLES[Tone.CHANGED])
            self._step_nodes[key].set_label(label)
            drawn = True
            if key in self._groups:
                groups.setdefault(id(self._groups[key][0]), self._groups[key])
            if key in self._variant_nodes:
                parents.setdefault(id(self._variant_nodes[key][0]), self._variant_nodes[key])
        for node, group in groups.values():
            rows = [state.row(k) for k in group.keys if state.in_view(k)]
            node.set_label(Text(presentation.group_line(group, rows), style="bold"))
        for parent, ids in parents.values():
            line = presentation.variants_line(ids, [state.row(k) for k in ids.keys if state.in_view(k)])
            parent.set_label(Text(line, style="bold" if ids.title else ""))
        if drawn:
            self._draw_graph()
            self._draw_variants()  # their counts (drawn only when the panel is shown)
            self._draw_providers()

    def _draw_run(self) -> None:
        state = self.vm.state()
        run = state.run
        self.query_one("#run-line", Static).update(
            Text(presentation.view_line(run, state.viewing), style=STYLES[presentation.PHASE_TONES[run.phase]])
        )
        idle = not self.vm.running and not state.read_only
        locked: list[Widget] = [self.query_one(f"#{name}") for name in LOCKED_WHILE_BUSY]
        if not idle and self.focused in locked:
            self._refocus = self.focused  # disabled, it loses the focus: given back when the run ends
        for widget in locked:
            widget.disabled = not idle
        if idle and self._refocus is not None:
            self._refocus.focus()
            self._refocus = None
        self._draw_profile_menu()
        self._draw_profiles()
        self.query_one("#stop", Button).disabled = not self.vm.running
        self._draw_variants()
        self._draw_providers()

    def _draw_variants(self) -> None:
        """The Variants panel, when shown: each variant on or off (usable when no run is going on), here or why not,
        its steps; its title counts those on."""
        panel = self.query_one("#variants", VerticalScroll)
        view = self.vm.variants_view()
        if view is None or not panel.display:
            return
        state = self.vm.state()
        panel.border_title = presentation.variants_tab(view)
        for row, box, line in zip(view.rows, panel.query(VariantBox), panel.query(".variant-line"), strict=True):
            with box.prevent(Checkbox.Changed):
                box.value = row.on
            box.disabled = not row.runs_here or not view.enabled
            steps = presentation.variant_steps([state.row(k) for k in row.keys])
            text = f"{presentation.variant_here(row)} · {steps}"
            assert isinstance(line, Static)
            line.update(Text(text, style=STYLES[presentation.variant_tone(row)]))

    def action_variants(self) -> None:
        """The recipe's variants instead of the tree (or the graph), or back to the tree."""
        if self.vm.variants_view() is None:
            self.notify(presentation.NO_VARIANTS)
            return
        panel = self.query_one("#variants", VerticalScroll)
        panel.display = not panel.display
        self.query_one("#graph", VerticalScroll).display = False
        self.query_one("#providers", Tree).display = False
        self.query_one("#steps", Tree).display = not panel.display
        self._draw_variants()

    def _draw_providers(self) -> None:
        """The Providers panel, when shown: a line per provider's variant taken that is not the build variant's own;
        its title counts them."""
        panel = self.query_one("#providers", Tree)
        state = self.vm.state()
        picks = provider_picks(state)
        if picks is None or not panel.display:
            return
        panel.border_title = presentation.providers_tab(picks)
        if picks == self._picks:
            return
        self._picks = picks
        panel.clear()
        panel.show_root = False
        for pick in picks:
            panel.root.add_leaf(presentation.pick_line(pick, state), data=pick.key)
        if not picks:
            panel.root.add_leaf(Text(presentation.NO_PICKS, style="dim"), data=None)

    def action_providers(self) -> None:
        """The providers' variants taken (those not exact) instead of the tree, or back to the tree."""
        if provider_picks(self.vm.state()) is None:
            self.notify(presentation.NO_PROVIDERS)
            return
        panel = self.query_one("#providers", Tree)
        panel.display = not panel.display
        self.query_one("#graph", VerticalScroll).display = False
        self.query_one("#variants", VerticalScroll).display = False
        self.query_one("#steps", Tree).display = not panel.display
        self._picks = None
        self._draw_providers()

    @on(Tree.NodeSelected, "#providers")
    def _pick_selected(self, event: Tree.NodeSelected[StepKey | None]) -> None:
        """A pick chosen: back to the tree, on its provide step."""
        key = event.node.data
        if key is not None and key in self._step_nodes:
            self.action_providers()
            self.query_one("#steps", Tree).move_cursor(self._step_nodes[key])

    def _draw_profile_menu(self) -> None:
        """The Profile menu's entries that apply now (they follow the selection too)."""
        menu = self.query_one("#profile-menu", Select)
        entries = tuple((label, value) for value, label, _ in presentation.profile_actions(self.vm.state()))
        if entries != self._profile_menu:
            self._profile_menu = entries
            with menu.prevent(Select.Changed):
                menu.set_options(entries)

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
        options = [(presentation.LIVE_RUN, LIVE)] + [(presentation.run_choice(r), r.run_id) for r in state.runs]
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
        actions = self.query_one("#actions", Grid)
        actions.remove_children()
        toggles = self.query_one("#configurations", Horizontal)
        toggles.remove_children()
        before = self.query_one("#details-before", Static)
        rows = self._rows()
        self._details_lines = presentation.selection_details(rows)
        before.display = False
        if not rows:
            details.update(presentation.SELECT_A_STEP)
            self._draw_step_mode(rows, locked=True)
            return
        form = self._form()
        if form is None:
            details.update(_sections(presentation.selection_sections(rows)))
        else:
            around = presentation.around_choices(form, rows)
            before.display = True
            before.update(_sections(around.before))
            details.update(_sections(around.after))
            self._draw_rows(around.rows)
        locked = self.vm.running or self.vm.state().read_only
        configurations = self.vm.configurations_form(*self.selected)
        toggles.display = configurations is not None
        if configurations is not None:
            toggles.mount(Static(presentation.CONFIGURATIONS, classes="configurations"))
            toggles.mount_all(
                ConfigurationBox(c, on=c in configurations.on, disabled=not configurations.enabled)
                for c in configurations.options
            )
        buttons = [ActionButton(presentation.RETRY, None, disabled=locked, tooltip=presentation.retry_tip(rows))]
        buttons += [
            ActionButton(presentation.action_label(a), a.name, disabled=locked, tooltip=a.description or None)
            for a in presentation.common_extras(rows)
        ]
        actions.mount_all(buttons)
        self._draw_step_mode(rows, locked)

    def _draw_step_mode(self, rows: tuple[StepRow, ...], locked: bool) -> None:
        """The choices of the selected checkouts (the view-model's form): there for checkouts only (kept, not drawn
        anew: a widget removed while it changes breaks). The text fields are filled when the selection changes, never
        while the user types."""
        form = self._form()
        shown = form is not None
        self.query_one("#choices", Vertical).display = shown
        self.query_one("#choices-reset", Horizontal).display = shown
        resets = [self.query_one(f"#choices-{r.value}", Button) for r, _, _ in presentation.RESETS]
        disabled = locked if form is None else not form.enabled
        workspace = self.query_one("#step-workspace", Checkbox)
        for widget in (*self._pickers().values(), *self._texts().values(), *resets, workspace):
            widget.disabled = disabled
        if form is None:
            return
        with workspace.prevent(Checkbox.Changed):
            workspace.value = form.workspace
        for choice, box in self._pickers().items():
            options = presentation.choice_options(form, rows, choice)
            with box.prevent(Select.Changed):
                if self._options_shown.get(box.id) != options:  # labels anew only when they change
                    self._options_shown[box.id] = options
                    box.set_options(_options(options))
                box.value = _value(form.current(choice))
                # the label drawn anew (Select does it only for another value); the reactive is the class attribute
                box.mutate_reactive(Select.value)  # type: ignore[misc]
        for choice, text in self._texts().items():
            text.placeholder = presentation.choice_placeholder(rows, choice)
        if self._choices_for != form.keys:
            self._choices_for = form.keys
            for choice, text in self._texts().items():
                text.value = form.text(choice)
        if self._refs_shown != form.refs:  # also when the checkouts were read again after the selection
            self._refs_shown = form.refs
            self._texts()[ChoiceField.REF].suggester = SuggestFromList(form.refs, case_sensitive=True)

    def _draw_rows(self, rows: Sequence[tuple[ChoiceField, presentation.Field | None]]) -> None:
        """A row per choice: its name, its editor, where its value comes from (one checkout); the others hidden."""
        shown = dict(rows)
        for choice in ChoiceField:
            row = self.query_one(f"#row-{choice.value}", Horizontal)
            row.display = choice in shown
            field = shown.get(choice)
            row.query_one(".choice-name", Static).update(Text(field.name if field is not None else choice.value))
            note = row.query_one(".choice-note", Static)
            note.update(Text(field.note if field is not None else ""))
            note.set_class(field is not None and field.tone is Tone.CHANGED, "changed")

    def _form(self) -> ChoicesForm | None:
        return self.vm.choices_form(*self.selected)

    def _pickers(self) -> dict[ChoiceField, Select[str]]:
        return {
            ChoiceField.MODE: self.query_one("#step-mode", Select),
            ChoiceField.DEPTH: self.query_one("#step-depth", Select),
        }

    def _texts(self) -> dict[ChoiceField, Input]:
        return {
            ChoiceField.REF: self.query_one("#step-ref", Input),
            ChoiceField.PATH: self.query_one("#step-path", Input),
        }

    def _draw_log(self) -> None:
        self.query_one("#log", RichLog).clear()
        rows = self._rows()
        for row in rows:
            self._write_log(self.vm.log(row.key), presentation.log_prefix(row, rows))

    def _write_log(self, lines: tuple[LogLine, ...], prefix: str) -> None:
        log = self.query_one("#log", RichLog)
        for line in lines:
            log.write(Text(prefix + line.text, style=Style(color="red") if line.stream is Stream.STDERR else ""))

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

        self._leave_then(presentation.switching_to(name), lambda: self._handle(self.vm.preview(name)), stay)

    @on(Select.Changed, "#problem-filter")
    def _problem_filter(self) -> None:
        self._draw_problems(force=True)

    @on(Tree.NodeSelected, "#problems")
    def _problem_selected(self, event: Tree.NodeSelected[StepKey | None]) -> None:
        key = event.node.data
        if key is not None and key in self._step_nodes:
            self.query_one("#steps", Tree).move_cursor(self._step_nodes[key])

    def action_graph(self) -> None:
        """The steps as a graph instead of the tree, or back."""
        graph = self.query_one("#graph", VerticalScroll)
        graph.display = not graph.display
        self.query_one("#variants", VerticalScroll).display = False
        self.query_one("#providers", Tree).display = False
        self.query_one("#steps", Tree).display = not graph.display
        self._draw_graph()

    @on(Checkbox.Changed, "#dependencies-only")
    def _dependencies_only(self, event: Checkbox.Changed) -> None:
        self.vm.set_dependencies_only(event.value)

    @on(events.Click, "#graph-lines")
    def _graph_clicked(self, event: events.Click) -> None:
        """A line of the graph clicked: its repository's steps (those drawn) selected."""
        if not 0 <= event.y < len(self._graph_keys) or not self._graph_keys[event.y]:
            return
        self.vm.select(*self._graph_keys[event.y])
        self._show_selection()
        self._draw_details()
        self._draw_log()
        self._draw_graph()

    def _draw_graph(self) -> None:
        """Drawn when shown: a repository per line under the number of its layer (a click on a line selects its
        steps); the ones every other depends on in a note above."""
        if not self.query_one("#graph", VerticalScroll).display:
            return
        state = self.vm.state()
        self.query_one("#graph-common", Static).update(Text(common_line(state.graph), style=STYLES[Tone.MUTED]))
        box = self.query_one("#dependencies-only", Checkbox)
        with box.prevent(Checkbox.Changed):
            box.value = state.dependencies_only
        lines = presentation.graph_lines(state)
        self._graph_keys = [line.keys for line in lines]
        selected = set(self.selected)
        text = Text()
        for line in lines:
            style = STYLES[line.tone] + Style(reverse=bool(selected & set(line.keys)))
            text.append(f"{line.layer:>2}  ")
            text.append(line.text, style=style)
            text.append(f"  {line.needs}".rstrip() + "\n", style=STYLES[Tone.MUTED])
        self.query_one("#graph-lines", Static).update(text)

    def action_problems(self) -> None:
        """The problems: shown and focused (their keys select a step); from there, hidden, back to the steps."""
        box = self.query_one("#problems-box", Vertical)
        problems = self.query_one("#problems", Tree)
        if box.display and self.focused is problems:
            box.display = False
            self.query_one("#steps", Tree).focus()
            return
        box.display = True
        problems.focus()

    @on(Select.Changed, "#step-mode, #step-depth")
    def _picked(self, event: Select.Changed) -> None:
        form = self._form()
        if form is None:
            return
        choice = ChoiceField.MODE if event.select.id == "step-mode" else ChoiceField.DEPTH
        request = self.vm.pick_choice(choice, _option_of(form, choice, event.value), *self.selected)
        if request is not None:
            self._handle(request)

    @on(Checkbox.Changed, "VariantBox")
    def _variant(self, event: Checkbox.Changed) -> None:
        if isinstance(event.checkbox, VariantBox):
            request = self.vm.set_variant(event.checkbox.variant, event.value)
            if request is not None:
                self._handle(request)

    @on(Checkbox.Changed, "ConfigurationBox")
    def _configuration(self, event: Checkbox.Changed) -> None:
        if isinstance(event.checkbox, ConfigurationBox):
            self.vm.set_configuration(event.checkbox.configuration, event.value)

    @on(Checkbox.Changed, "#step-workspace")
    def _workspace(self, event: Checkbox.Changed) -> None:
        form = self._form()
        if form is not None and event.value != form.workspace:
            self._handle(self.vm.set_checkout_workspace(event.value, *self.selected))
            self._choices_for = None  # the folder field filled again: one's own checkout is no longer chosen

    @on(Button.Pressed, "#choices-undo, #choices-defaults")
    def _reset_selected(self, event: Button.Pressed) -> None:
        if self._form() is not None:
            self._reset_choices(Reset(str(event.button.id).removeprefix("choices-")), self.selected)

    @on(Select.Changed, "#every-choice")
    def _reset_every(self, event: Select.Changed) -> None:
        """A menu: what was chosen is done, then the prompt comes back."""
        if event.value is Select.NULL:  # the menu back to its prompt
            return
        event.select.clear()
        self._reset_choices(Reset(event.value), self.vm.checkout_keys())

    def _reset_choices(self, reset: Reset, keys: Keys) -> None:
        self._handle(self.vm.reset_choices(reset, *keys))
        self._choices_for = None  # the text fields filled again
        self._draw_step_mode(self._rows(), locked=self.vm.running or self.vm.state().read_only)

    @on(Input.Submitted, "#step-ref, #step-path")
    @on(Input.Blurred, "#step-ref, #step-path")
    def _typed(self, event: Input.Submitted | Input.Blurred) -> None:
        """Enter, or the field left: the value typed applied (the view-model knows when it changed)."""
        choice = ChoiceField.REF if event.input.id == "step-ref" else ChoiceField.PATH
        request = self.vm.type_choice(choice, event.value, *self.selected)
        if request is not None:
            self._handle(request)
        self._mark_pending()

    @on(Input.Changed, "#step-ref, #step-path")
    def _mark_pending(self) -> None:
        """A value typed and not applied yet: marked, until Enter or the field is left."""
        form = self._form()
        for choice, text in self._texts().items():
            text.set_class(form is not None and form.pending(choice, text.value), "pending")

    @on(Select.Changed, "#profile-menu")
    def _profile_menu_chosen(self, event: Select.Changed) -> None:
        """A menu: what was chosen is done, then the prompt comes back."""
        if event.value is Select.NULL:
            return
        event.select.clear()
        action = presentation.ProfileAction(str(event.value))
        match action:
            case presentation.ProfileAction.SAVE:
                self._handle(self.vm.overwrite_profile())
            case presentation.ProfileAction.SAVE_AS:
                self._ask_name(presentation.NAME_PROMPTS[action], self.vm.save_profile)
            case presentation.ProfileAction.DUPLICATE:
                self._ask_name(presentation.NAME_PROMPTS[action], self.vm.duplicate_profile)
            case presentation.ProfileAction.RENAME:
                self._ask_name(presentation.NAME_PROMPTS[action], self.vm.rename_profile)
            case presentation.ProfileAction.DELETE:
                self._handle(self.vm.delete_profile())
            case presentation.ProfileAction.DISCARD:
                self._handle(self.vm.discard_choices())
            case presentation.ProfileAction.EDIT | presentation.ProfileAction.NEW:
                self.open_editor(new=action is presentation.ProfileAction.NEW)
            case _:  # pragma: no cover - mypy proves every action is matched
                assert_never(action)
        self._choices_for = None

    def open_editor(self, *, new: bool) -> None:
        """The profile editor of the current profile (``new``: of a new one, from the selected steps)."""
        editor = ProfileEditor.open(self.vm, new=new)
        if isinstance(editor, Refused):
            self._handle(editor)
            return
        self.call_later(self.push_screen, ProfileEditorScreen(editor))  # after the menu closed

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

        def answered(answer: presentation.ProfileAction | None) -> None:
            match answer:
                case presentation.ProfileAction.DISCARD:
                    self._handle(self.vm.discard_choices())
                    after()
                case presentation.ProfileAction.SAVE:
                    done = self.vm.overwrite_profile()
                    self._handle(done)
                    (after if isinstance(done, Done) else stay)()
                case presentation.ProfileAction.SAVE_AS:
                    prompt = presentation.NAME_PROMPTS[presentation.ProfileAction.SAVE_AS]
                    self.call_later(self._ask_name, prompt, self.vm.save_profile, after)
                case _:
                    stay()

        question = presentation.leave_question(state, leaving)
        self.push_screen(LeaveScreen(question, presentation.leave_answers(state)), answered)

    @on(Select.Changed, "#shown")
    def _shown(self, event: Select.Changed) -> None:
        self._handle(self.vm.view(None if event.value == LIVE else str(event.value)))

    @on(Tree.NodeHighlighted, "#steps")
    def _highlighted(self, event: Tree.NodeHighlighted[Keys]) -> None:
        keys = event.node.data
        if keys in self._own_moves:  # the app's own move, handled after the run moved on: not the user's choice
            while self._own_moves.popleft() != keys:
                pass
            return
        if keys is None or keys == self.selected:  # nothing new
            return
        self.vm.select(*keys)  # the user chose: the selection stays (f follows the run again)
        self._draw_profile_menu()
        self._draw_graph()
        self._draw_details()
        self._draw_log()

    @on(Button.Pressed, "#run")
    def action_run(self) -> None:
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
        self.vm.set_follow(True)

    def action_only_running(self) -> None:
        self.vm.set_only_running(not self.vm.state().only_running)

    @on(Checkbox.Changed, "#only-running")
    def _only_running(self, event: Checkbox.Changed) -> None:
        if event.value != self.vm.state().only_running:
            self.vm.set_only_running(event.value)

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
        self._leave_then(presentation.QUITTING, self._quit, lambda: None)

    def _quit(self) -> None:
        self.vm.stop()
        self.vm.wait(10)
        self.exit(False)

    def action_open_project(self) -> None:
        """Another project: the start screen again (refused while a run goes on; choices not saved asked first)."""
        refused = self.vm.may_leave()
        if refused is not None:
            self._handle(refused)
            return
        self._leave_then(presentation.SWITCHING_PROJECT, lambda: self.exit(True), lambda: None)

    def action_move_workspace(self) -> None:
        """The workspace moved to another folder, or back in the project folder (asked there, then the plan)."""
        place = self.vm.workspace_place()
        if place is None:
            self._handle(self.vm.move_workspace(None))  # refused: told why
            return

        def answered(answer: MoveTo | None) -> None:
            if answer is not None:
                self._handle(self.vm.move_workspace(answer.folder))

        where = presentation.workspace_where(place, self.session.workspace)
        self.push_screen(WorkspaceScreen(where, home=place.linked), answered)

    def action_copy_path(self) -> None:
        """A folder of the project or of the selected step, its path copied (the terminal's clipboard: also over
        ssh); the TUI opens no program of its own."""
        places = self.vm.project_places()
        if len(self.selected) == 1:
            places += self.vm.places(self.selected[0])

        def picked(path: Path | None) -> None:
            if path is not None:
                self.copy_to_clipboard(str(path))
                self.notify(presentation.copied(path), markup=False)

        self.push_screen(PlacesScreen(places), picked)


def run_tui(session: Session | None) -> int:
    """The main screen of ``session``; none, or another project asked for: the start screen first (quit there:
    done)."""
    while True:
        if session is None:
            opened = StartApp().run()
            if opened is None:
                return 0
            session = opened.session
        if not CsorchestratorTui(session).run():
            return 0
        session = None


def _only(node: TreeNode, shown: frozenset[StepKey]) -> TreeNode | None:
    """``node`` with its steps shown, or ``None``."""
    keys = tuple(k for k in node.keys if k in shown)
    return TreeNode(node.step_id, keys, node.title) if keys else None
