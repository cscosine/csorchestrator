"""The profile editor screen: the recipe left, the profile's selections right, Add (``a``) / Remove (``r``) between
them (space marks more lines of the recipe), the picked selection's checkboxes below it; Save, Save as…, Cancel
(Escape). It draws ``ProfileEditor.state()``
and forwards the developer's input: every rule and word is the view-model's and ``presentation``'s."""

from enum import Enum
from typing import ClassVar

from rich.style import Style
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Grid, Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, OptionList, SelectionList, Static
from textual.widgets.option_list import Option
from textual.widgets.selection_list import Selection

from csorchestrator.application import presentation
from csorchestrator.application.profile_editor import ProfileEditor, ProfileLine, SelectionForm
from csorchestrator.application.tui.dialogs import ConfirmScreen, NameScreen
from csorchestrator.application.tui.styles import STYLES
from csorchestrator.application.view_model import Confirm, Discard, Done, Refused, Request, Started
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.profile import Target

HEADING = "heading"
"""The value of the tags' heading in the recipe list: nothing to pick."""


class ToggleKind(Enum):
    ACTION = "action"
    CONFIGURATION = "configuration"
    VARIANT = "variant"


TOGGLE_WIDTH = 16
"""The narrowest column of checkboxes."""
TOGGLE_MARGIN = 6
"""A checkbox's width beyond its label (the box, the spaces)."""


class ToggleBox(Checkbox):
    """One checkbox of the picked selection: an action (``None``: the default), a configuration or a variant."""

    def __init__(self, label: str, value: str | Configuration | None, kind: ToggleKind, *, on: bool) -> None:
        super().__init__(label, on, compact=True)
        self.value_of = value
        self.kind = kind


class ProfileEditorScreen(ModalScreen[bool]):
    """True: a profile saved (the main window shows it); False: nothing saved."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", presentation.KEY_HELP["cancel"]),
        Binding("a", "add", presentation.KEY_HELP["add"]),
        Binding("r", "remove", presentation.KEY_HELP["remove"]),
        Binding("ctrl+s", "save", presentation.KEY_HELP["save"]),
    ]
    DEFAULT_CSS = """
    ProfileEditorScreen { align: center middle; }
    #editor { width: 95%; height: 90%; border: thick $primary; padding: 0 1; background: $surface; }
    #editor-title { text-style: bold; }
    #panes { height: 1fr; }
    #left, #right { width: 1fr; }
    #middle { width: 14; align: center middle; padding: 0 1; }
    #middle Button { width: 100%; margin-bottom: 1; }
    #recipe, #selections { height: 1fr; }
    #form { height: auto; }
    .form-row { height: auto; }
    .form-boxes { grid-size: 3; grid-gutter: 0 1; height: auto; }
    .form-boxes ToggleBox { width: 100%; }
    #problems { color: $error; height: auto; }
    #answers { height: auto; }
    #editor-status { width: 1fr; }
    #answers Button { margin-left: 1; }
    """

    def __init__(self, editor: ProfileEditor) -> None:
        super().__init__()
        self.editor = editor
        self._targets: list[Target | None] = []
        self._rows: tuple[ProfileLine, ...] = ()
        self._profile_keys: list[tuple[int, Target | None]] = []
        self._form_drawn: tuple[int | None, SelectionForm | None] | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="editor"):
            yield Static(id="editor-title")
            with Horizontal(id="panes"):
                with Vertical(id="left"):
                    yield Static(Text(presentation.EDITOR_RECIPE))
                    yield Input(placeholder=presentation.EDITOR_FILTER, id="filter")
                    yield SelectionList[object](id="recipe")
                with Vertical(id="middle"):
                    yield Button(presentation.EDITOR_ADD, compact=True, id="add", tooltip=presentation.EDITOR_ADD_TIP)
                    yield Button(
                        presentation.EDITOR_REMOVE, compact=True, id="remove", tooltip=presentation.EDITOR_REMOVE_TIP
                    )
                with Vertical(id="right"):
                    yield Static(Text(presentation.EDITOR_PROFILE))
                    yield OptionList(id="selections")
                    yield Vertical(id="form")
            yield Static(id="problems")
            with Horizontal(id="answers"):
                yield Static(id="editor-status")
                yield Button(presentation.EDITOR_SAVE, variant="primary", compact=True, id="save")
                yield Button(presentation.EDITOR_SAVE_AS, compact=True, id="save-as")
                yield Button(presentation.EDITOR_CANCEL, compact=True, id="cancel")

    def on_mount(self) -> None:
        self._draw()
        self.query_one("#recipe", SelectionList).focus()

    # --- drawing ---

    def _draw(self) -> None:
        state = self.editor.state()
        self.query_one("#editor-title", Static).update(Text(presentation.editor_title(state)))
        recipe: SelectionList[object] = self.query_one("#recipe", SelectionList)
        self._targets = [line.target for line in state.recipe]
        texts = [
            Text(
                presentation.recipe_line_text(line),
                style=STYLES[presentation.recipe_line_tone(line)] + Style(reverse=line.highlighted),
            )
            for line in state.recipe
        ]
        values: list[object] = [t if t is not None else HEADING for t in self._targets]
        with self.prevent(SelectionList.SelectedChanged, OptionList.OptionHighlighted):
            if [recipe.get_option_at_index(i).value for i in range(recipe.option_count)] == values:
                for i, text in enumerate(texts):
                    recipe.replace_option_prompt_at_index(i, text)  # in place: the scroll and the cursor stay
            else:
                recipe.clear_options()
                recipe.add_options(
                    Selection(text, value, value in state.left, disabled=value is HEADING)
                    for text, value in zip(texts, values, strict=True)
                )
            marked = [v for v in recipe.selected if v not in state.left]
            if marked and not state.left:  # added: the marks cleared
                recipe.deselect_all()
        self._rows = state.profile
        selections = self.query_one("#selections", OptionList)
        prompts = [
            Text(
                presentation.profile_line_text(state, line),
                style=STYLES[presentation.profile_line_tone(line)],
            )
            for line in state.profile
        ]
        keys = [(line.selection, line.line.target if line.line is not None else None) for line in state.profile]
        with self.prevent(OptionList.OptionHighlighted):
            if keys == self._profile_keys:
                for i, prompt in enumerate(prompts):
                    selections.replace_option_prompt_at_index(i, prompt)
            else:
                self._profile_keys = keys
                selections.clear_options()
                selections.add_options(Option(prompt) for prompt in prompts)
            shown = selections.highlighted
            if shown is None or shown >= len(state.profile) or state.profile[shown].selection != state.right:
                selections.highlighted = next(
                    (i for i, line in enumerate(state.profile) if line.line is None and line.selection == state.right),
                    None,
                )
        self._draw_form()
        self.query_one("#add", Button).disabled = not state.can_add
        self.query_one("#remove", Button).disabled = not state.can_remove
        self.query_one("#save", Button).disabled = not state.can_save
        self.query_one("#save-as", Button).disabled = not state.can_save_as
        self.query_one("#problems", Static).update(Text("\n".join(presentation.diagnostic_lines(state.problems))))

    def _draw_form(self) -> None:
        state = self.editor.state()
        shape = (state.right, state.form)
        if shape == self._form_drawn:
            return
        self._form_drawn = shape
        holder = self.query_one("#form", Vertical)
        holder.remove_children()
        form = state.form
        if form is None:
            holder.mount(Static(Text(presentation.EDITOR_NOTHING_PICKED)))
            return
        rows: list[tuple[str, list[ToggleBox]]] = [
            (
                presentation.EDITOR_ACTIONS,
                [
                    ToggleBox(
                        presentation.action_toggle(t.value),
                        t.value,
                        ToggleKind.ACTION,
                        on=t.on,
                    )
                    for t in form.actions
                ],
            ),
            (
                presentation.EDITOR_CONFIGURATIONS,
                [ToggleBox(t.value.name, t.value, ToggleKind.CONFIGURATION, on=t.on) for t in form.configurations],
            ),
            (
                presentation.EDITOR_VARIANTS,
                [
                    ToggleBox(presentation.variant_toggle(state, t.value), t.value, ToggleKind.VARIANT, on=t.on)
                    for t in form.variants
                ],
            ),
        ]
        width = self.query_one("#right").size.width or self.size.width // 2  # before the first layout: about half
        for label, boxes in rows:
            if boxes:
                longest = max(len(str(b.label)) for b in boxes) + TOGGLE_MARGIN
                grid = Grid(*boxes, classes="form-boxes")
                grid.styles.grid_size_columns = max(1, width // max(longest, TOGGLE_WIDTH))
                holder.mount(Vertical(Static(Text(label)), grid, classes="form-row"))

    def on_resize(self) -> None:
        """The checkboxes in as many columns as fit the new width."""
        self._form_drawn = None
        self.call_after_refresh(self._draw_form)

    # --- the developer ---

    @on(Input.Changed, "#filter")
    def _filtered(self, event: Input.Changed) -> None:
        self.editor.set_filter(event.value)
        self._draw()

    @on(SelectionList.SelectedChanged, "#recipe")
    @on(OptionList.OptionHighlighted, "#recipe")
    def _left_picked(self) -> None:
        """The lines marked (space), else the line under the cursor."""
        recipe: SelectionList[object] = self.query_one("#recipe", SelectionList)
        marked = [v for v in recipe.selected if isinstance(v, Target)]
        cursor = recipe.highlighted
        under = self._targets[cursor] if cursor is not None and cursor < len(self._targets) else None
        self.editor.pick_left(*(marked or ([under] if under is not None else [])))
        self._draw()

    @on(OptionList.OptionHighlighted, "#selections")
    def _right_picked(self, event: OptionList.OptionHighlighted) -> None:
        """A selection, or a line under it: that selection."""
        if event.option_index < len(self._rows):
            self.editor.pick_right(self._rows[event.option_index].selection)
        self._draw()

    @on(Checkbox.Changed)
    def _toggled(self, event: Checkbox.Changed) -> None:
        box = event.checkbox
        if not isinstance(box, ToggleBox):
            return
        match box.kind, box.value_of:
            case ToggleKind.CONFIGURATION, Configuration() as configuration:
                refused = self.editor.set_configuration(configuration, event.value)
            case ToggleKind.VARIANT, str(variant):
                refused = self.editor.set_variant(variant, event.value)
            case _:
                value = box.value_of if isinstance(box.value_of, str) else None
                refused = self.editor.set_action(value, event.value)
        self._form_drawn = None  # drawn again: a refused box back as it was
        if refused is not None:
            self._show(refused)
        else:
            self._draw()

    @on(Button.Pressed, "#add")
    def action_add(self) -> None:
        self._show(self.editor.add())

    @on(Button.Pressed, "#remove")
    def action_remove(self) -> None:
        self._show(self.editor.remove())

    @on(Button.Pressed, "#save")
    def action_save(self) -> None:
        if self.editor.state().can_save and self._show(self.editor.save()):
            self.dismiss(True)

    @on(Button.Pressed, "#save-as")
    def _save_as(self) -> None:
        def named(name: str | None) -> None:
            if name is not None and self._show(self.editor.save_as(name)):
                self.dismiss(True)

        self.app.push_screen(NameScreen(presentation.EDITOR_NAME_PROMPT), named)

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        asked = self.editor.cancel()
        if asked is None:
            self.dismiss(False)
        else:
            self._show(asked)

    def _show(self, request: Request) -> bool:
        """Drawn again; True: done."""
        done = False
        match request:
            case Done(message=message):
                self.query_one("#editor-status", Static).update(Text(message))
                done = True
            case Refused(diagnostics=diagnostics):
                self.app.notify(
                    "\n".join(presentation.diagnostic_lines(diagnostics)), severity="error", timeout=8, markup=False
                )
            case Confirm(question=question, go=go):

                def answered(yes: bool | None) -> None:
                    if yes and self._show(go()):
                        self.dismiss(False)

                self.app.push_screen(ConfirmScreen(question), answered)
            case Started() | Discard():  # pragma: no cover - the editor asks neither
                pass
        self._draw()
        return done
