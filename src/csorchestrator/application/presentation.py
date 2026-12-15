"""How the shells write the view-model's state: the same words and marks in the TUI and the GUI, without a toolkit."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import Path
from typing import assert_never

from csorchestrator.application.checkouts import ChoiceField, Setting, Verdict, depth_text
from csorchestrator.application.graph import COMMON_MARK, STANDALONE, Graph, Node
from csorchestrator.application.profile_editor import Coverage, EditorState, LineKind, ProfileLine, RecipeLine
from csorchestrator.application.start import RecentRow
from csorchestrator.application.view_model import (
    ChoicesForm,
    FormPlace,
    FromRecipe,
    GroupNode,
    Option,
    PlaceKind,
    ProviderPick,
    Reset,
    RunPhase,
    RunView,
    Shown,
    StepRow,
    StepStatus,
    TreeNode,
    VariantRow,
    VariantsView,
    ViewState,
)
from csorchestrator.application.view_model import Place as OpenPlace
from csorchestrator.domain.checkout import CheckoutMode
from csorchestrator.domain.configuration import Configuration, OnlyConfigurations
from csorchestrator.domain.diagnostic import Level
from csorchestrator.domain.host import HostVerdict, OffByDefault, Unrunnable
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Decision, Reused, Selected, Skipped
from csorchestrator.domain.profile import (
    AllSteps,
    DefaultAction,
    GroupTarget,
    KeyTarget,
    NamedActions,
    OnlyCompilers,
    OnlyVariants,
    Selection,
    TagTarget,
    Target,
)
from csorchestrator.domain.scope import Variant
from csorchestrator.domain.step import Action
from csorchestrator.domain.workspace import STANDALONE_WORKSPACE
from csorchestrator.engine.clean import Area, Kept
from csorchestrator.engine.history import RecordedRun
from csorchestrator.engine.move_workspace import Place
from csorchestrator.engine.run_record import FROM_RECIPE
from csorchestrator.toolbox.opener import Tool

STATUS_MARKS = {
    StepStatus.PENDING: "·",
    StepStatus.RUNNING: "▶",
    StepStatus.SUCCESS: "✔",
    StepStatus.FAILED: "✘",
    StepStatus.INTERRUPTED: "■",
    StepStatus.SKIPPED: "–",
    StepStatus.REUSED: "=",
}


class Tone(Enum):
    """What a colour means; each shell maps it to its own colour."""

    NEUTRAL = "neutral"
    ACTIVE = "active"
    GOOD = "good"
    BAD = "bad"
    MUTED = "muted"
    WARNING = "warning"
    RECIPE = "recipe"
    """The recipe's value, offered as a choice."""
    CHANGED = "changed"
    """A value that is not the recipe's: a choice of a profile, of the developer's file, of the command line, made
    here."""


STATUS_TONES = {
    StepStatus.PENDING: Tone.NEUTRAL,
    StepStatus.RUNNING: Tone.ACTIVE,
    StepStatus.SUCCESS: Tone.GOOD,
    StepStatus.FAILED: Tone.BAD,
    StepStatus.INTERRUPTED: Tone.BAD,
    StepStatus.SKIPPED: Tone.MUTED,
    StepStatus.REUSED: Tone.MUTED,
}

PHASE_TONES = {
    RunPhase.IDLE: Tone.NEUTRAL,
    RunPhase.RUNNING: Tone.ACTIVE,
    RunPhase.STOPPING: Tone.ACTIVE,
    RunPhase.SUCCESS: Tone.GOOD,
    RunPhase.FAILED: Tone.BAD,
    RunPhase.INTERRUPTED: Tone.BAD,
    RunPhase.UNFINISHED: Tone.MUTED,
}


CHANGED_MARK = "◆"
"""After a step whose checkout differs from the recipe."""

VERDICT_TONES = {Verdict.OK: Tone.GOOD, Verdict.WARNING: Tone.WARNING, Verdict.FAILS: Tone.BAD}
LEVEL_TONES = {Level.ERROR: Tone.BAD, Level.WARNING: Tone.WARNING, Level.INFO: Tone.NEUTRAL}


@dataclass(frozen=True)
class Field:
    """One value of the details: a table row in the shells, a line in text."""

    name: str
    value: str
    tone: Tone = Tone.NEUTRAL
    note: str = ""
    """Where the value comes from and the recipe's value, when it is not the recipe's; a hint."""
    under: bool = False
    """It belongs to the field before it (a hint under its error)."""
    choice: ChoiceField | None = None
    """The choice that changes it: where a UI puts that choice's editor."""

    def line(self) -> str:
        return ("  " if self.under else "") + f"{self.name}: {self.value}" + (f" ({self.note})" if self.note else "")


@dataclass(frozen=True)
class Section:
    title: str
    fields: tuple[Field, ...]


def choice_options(form: ChoicesForm, rows: Sequence[StepRow], choice: ChoiceField) -> list[tuple[str, Option]]:
    """A picker's options, labelled: the default (what no choice here gives, and from where), the recipe's, then
    each value."""
    return [(option_label(rows, choice, option), option) for option in form.options(choice)]


def option_label(rows: Sequence[StepRow], choice: ChoiceField, option: Option) -> str:
    """An option as a picker shows it, on the row named by its choice (no ``mode:`` before it)."""
    name = choice.value
    match option:
        case None:
            return _default_label(rows, name)
        case FromRecipe():
            return _recipe_label(rows, name)
        case CheckoutMode():
            return option.value
        case int():
            return depth_text(option or None)
        case _:  # pragma: no cover - mypy proves every option is matched
            assert_never(option)


def choice_placeholder(rows: Sequence[StepRow], choice: ChoiceField) -> str:
    """What an empty text editor shows: the value the next run uses, and what to type."""
    match choice:
        case ChoiceField.REF:
            return f"{shown_value(rows, 'ref')}  (a branch, tag or commit; Enter)"
        case ChoiceField.PATH:
            own = shown_value(rows, "your own checkout")
            return own or f"folder {shown_value(rows, 'folder')}; or the folder of your own checkout (Enter)"
        case ChoiceField.MODE | ChoiceField.DEPTH:
            return ""
        case _:  # pragma: no cover - mypy proves every field is matched
            assert_never(choice)


@dataclass(frozen=True)
class AroundChoices:
    """The details of the selection split around the rows of its choices: what comes before them, a row per
    choice, what comes after. One checkout: its fields before its first choice, the choices on the rows of the
    values they change (each with its field), the rest. Several: the group's title, a row per choice (no field),
    every detail."""

    before: Sequence[tuple[str | None, Sequence[Section]]]
    rows: Sequence[tuple[ChoiceField, Field | None]]
    after: Sequence[tuple[str | None, Sequence[Section]]]


def around_choices(form: ChoicesForm, rows: Sequence[StepRow]) -> AroundChoices:
    sections: list[tuple[str | None, list[Section]]] = list(selection_sections(rows))
    if form.place is FormPlace.GROUP:
        return AroundChoices([(choices_title(form), [])], [(c, None) for c in form.fields], sections)
    (title, secs) = sections[0]
    for i, section in enumerate(secs):
        at = [j for j, f in enumerate(section.fields) if f.choice is not None and f.choice in form.fields]
        if at:
            first, last = at[0], at[-1]
            before = [*secs[:i], Section(section.title, section.fields[:first])]
            choices = [(f.choice, f) for f in section.fields[first : last + 1] if f.choice is not None]
            after = [Section("", section.fields[last + 1 :]), *secs[i + 1 :]]
            return AroundChoices([(title, before)], choices, [(None, after)])
    return AroundChoices([(title, secs)], [], [])


def choices_title(form: ChoicesForm) -> str:
    """The group of the choices of several checkouts."""
    return f"the {len(form.keys)} selected checkouts"


PENDING_TIP = "typed, not applied yet: Enter, or leave the field"
"""A text editor holding a value not applied yet."""

MODE_TIP = "the mode of the selected checkouts in the next runs, over every other choice"
DEPTH_TIP = "the commits fetched for the selected checkouts, over every other choice"
FOLDER = "Folder…"
FOLDER_TIP = "choose the folder of your own checkout of it, used as it is"
FOLDER_DIALOG = "Your own checkout"
WORKSPACE = "workspace folder"
WORKSPACE_TIP = (
    "the workspace's folder, not your own checkout of cs-workspace.local.toml's [repos]: for this session only, "
    "no profile can say it ([repos] is over every profile)"
)


def _settings(rows: Sequence[StepRow], name: str, *, defaults: bool) -> list[Setting]:
    views = [(r.checkout.defaults if defaults else r.checkout.view) for r in rows if r.checkout is not None]
    return [s for v in views if v is not None for s in v.settings if s.name == name]


def _default_label(rows: Sequence[StepRow], name: str) -> str:
    """``default (update, recipe)``: what no choice here gives, and from where; ``default (each its own)``."""
    found = {(s.value, s.origin.where) for s in _settings(rows, name, defaults=True)}
    if len(found) != 1:
        return "default (each its own)"
    ((value, where),) = found
    return f"default ({value}, {where})"


def _recipe_label(rows: Sequence[StepRow], name: str) -> str:
    """``update [recipe]``; ``[recipe] each its own``."""
    found = {s.recipe if s.recipe is not None else s.value for s in _settings(rows, name, defaults=False)}
    return f"{found.pop()} [recipe]" if len(found) == 1 else "[recipe] each its own"


class ProfileAction(StrEnum):
    """An entry of the Profile menu; ``SAVE``, ``SAVE_AS`` and ``DISCARD`` are also the answers to the question
    before leaving a profile with choices not saved."""

    SAVE = "save"
    SAVE_AS = "save-as"
    DUPLICATE = "duplicate"
    RENAME = "rename"
    DELETE = "delete"
    DISCARD = "discard"
    EDIT = "edit"
    NEW = "new"


PROFILE_ACTIONS: tuple[tuple[ProfileAction, str, str], ...] = (
    (ProfileAction.SAVE, "Save", "the choices made here saved in the current profile (one of yours)"),
    (ProfileAction.SAVE_AS, "Save as…", "the current profile with the choices made here, as a new profile"),
    (ProfileAction.DUPLICATE, "Duplicate…", "a copy of the current profile as it is saved, under another name"),
    (ProfileAction.RENAME, "Rename…", "another name for the current profile (one of yours)"),
    (ProfileAction.DELETE, "Delete…", "the current profile deleted from cs-workspace.local.toml (one of yours)"),
    (ProfileAction.DISCARD, "Discard the choices", "the choices made here dropped: the profile as it is saved"),
    (ProfileAction.EDIT, "Edit…", "what the current profile runs: its steps, tags, actions and configurations"),
    (ProfileAction.NEW, "New…", "a new profile, starting from the current one"),
)
"""The Profile menu: a value, a label, a tooltip."""

NAME_PROMPTS = {
    ProfileAction.SAVE_AS: "Save the profile and the choices made here, as a new profile named:",
    ProfileAction.DUPLICATE: "A copy of the profile, as it is saved, named:",
    ProfileAction.RENAME: "The new name of the profile:",
    ProfileAction.NEW: "The new profile, named:",
}
"""The question of the actions that need a name."""

NAME_RULE = "its name: letters, digits, - and _"

LEAVE_ANSWERS: tuple[tuple[ProfileAction, str], ...] = (
    (ProfileAction.SAVE, "Save"),
    (ProfileAction.SAVE_AS, "Save as…"),
    (ProfileAction.DISCARD, "Discard"),
)
"""The answers to ``leave_question`` (Save: one's own profile only), then ``STAY``."""


def profile_actions(state: ViewState) -> tuple[tuple[ProfileAction, str, str], ...]:
    """The Profile menu's entries that apply now: Save, Rename and Delete for one's own profile, Save and Discard
    when there are choices to save; Edit… for one's own profile, New… (from the current one) but when a past run is
    shown."""
    usable = {
        ProfileAction.SAVE: state.own and state.unsaved,
        ProfileAction.SAVE_AS: True,
        ProfileAction.DUPLICATE: True,
        ProfileAction.RENAME: state.own,
        ProfileAction.DELETE: state.own,
        ProfileAction.DISCARD: state.unsaved,
        ProfileAction.EDIT: state.own,
        ProfileAction.NEW: not state.read_only,
    }
    return tuple(a for a in PROFILE_ACTIONS if usable[a[0]])


def leave_answers(state: ViewState) -> tuple[tuple[ProfileAction, str], ...]:
    return tuple(a for a in LEAVE_ANSWERS if state.own or a[0] is not ProfileAction.SAVE)


def switching_to(profile: str) -> str:
    """What a profile picked in the picker leaves for (``leave_question``)."""
    return f"switching to profile {profile}"


QUITTING = "quitting"


def leave_question(state: ViewState, leaving: str) -> str:
    """Before leaving a profile (``leaving``: ``switching_to``, ``QUITTING``) with choices not saved."""
    name = state.profile or "all"
    where = "Save keeps them in it, " if state.own else f"{name} is not one of yours: "
    return (
        f"The choices made here are not saved in profile {name}. {where}Save as… makes a new profile of them, "
        f"Discard drops them; then {leaving}."
    )


RESETS: tuple[tuple[Reset, str, str], ...] = (
    (Reset.UNDO, "Undo here", "take back the choices made here: as the profile and the developer's file say"),
    (
        Reset.DEFAULTS,
        "Defaults",
        "no longer edited, here or by the profile (saved with it): the recipe, then cs-workspace.local.toml's [repos]",
    ),
)
"""The two resets of the choices, for the selection and for every checkout: a value, a label, a tooltip."""


def every_checkout(label: str) -> str:
    """A reset of the Choices menu: for every checkout."""
    return f"{label}: every checkout"


def for_selection(tooltip: str) -> str:
    """A reset's button under the details: for the selected checkouts."""
    return f"{tooltip}; the selected checkouts"


CLEAN_CHOICES: tuple[tuple[str, str, Area | None], ...] = (
    ("history", "the run history", None),
    ("src", "the checkouts (src)", Area.SRC),
    ("build", "the build folders (build)", Area.BUILD),
    ("install", "the installed files (install)", Area.INSTALL),
    ("deploy", "the deployments (deploy)", Area.DEPLOY),
    ("all", "the workspace, the run history kept", Area.ALL),
)
"""The shells' Clean menu: a value, its label, the area (``None``: the run history)."""


def variants_here_lines(verdicts: Mapping[Variant, HostVerdict]) -> list[str]:
    """How many of the recipe's variants run here, those off unless chosen (``--variant``), and why each other does
    not (none with a platform: nothing)."""
    if not any(v.platform is not None for v in verdicts):
        return []
    runs = [v for v, reason in verdicts.items() if reason is None]
    lines = [f"variants: {len(runs)} of {len(verdicts)} run on this host" + (":" if runs else "")]
    lines += [f"  {v.name}" for v in runs]
    chosen_only = [(v, r) for v, r in verdicts.items() if isinstance(r, OffByDefault)]
    if chosen_only:
        lines.append("off by default, run when chosen (--variant):")
        lines += [f"  {v.name}: {reason.describe()}" for v, reason in chosen_only]
    others = [(v, r) for v, r in verdicts.items() if isinstance(r, Unrunnable)]
    if others:
        lines.append("not here:")
        lines += [f"  {v.name}: {reason.describe()}" for v, reason in others]
    return lines


def decision_mark(decision: Decision | None) -> str:
    """``+`` runs, ``-`` skipped, ``=`` done by another step, as ``describe``."""
    match decision:
        case None:
            return " "
        case Selected():
            return "+"
        case Skipped():
            return "-"
        case Reused():
            return "="
        case _:  # pragma: no cover - mypy proves every decision is matched
            assert_never(decision)


def duration(seconds: float | None) -> str:
    return f"{seconds:.1f}s" if seconds is not None else ""


def status_text(row: StepRow) -> str:
    """The status column: what the run did with the step, else how it ended last time."""
    if row.status is None:
        return f"last: {row.last.outcome.value}" if row.last is not None else ""
    text = row.status.value
    if row.status is StepStatus.RUNNING and row.action is not None:
        text += f" ({row.action})"
    return text


def tone(row: StepRow) -> Tone:
    """The run's status; before a run, a step that would run plain, the others dimmed."""
    if row.status is not None:
        return STATUS_TONES[row.status]
    return Tone.NEUTRAL if isinstance(row.decision, Selected) else Tone.MUTED


def plan_text(row: StepRow) -> str:
    """What the plan does with a step: its actions and configurations (``build, install · debug, release``; each
    action with its own when they differ), or why it does not run."""
    match row.decision:
        case None:
            return ""
        case Selected(runs=runs):
            configurations = {r.configurations for r in runs}
            if not runs:
                return ""
            if len(configurations) > 1:
                return ", ".join(r.describe() for r in runs)
            names = ", ".join(r.action.name for r in runs)
            [shared] = configurations
            return f"{names} · " + ", ".join(c.name for c in shared) if shared else names
        case Skipped() | Reused():
            return row.decision.describe()
        case _:  # pragma: no cover - mypy proves every decision is matched
            assert_never(row.decision)


def row_line(row: StepRow, *, short: bool = False) -> str:
    """One line per step: decision, status mark, name, what it runs, status, duration. ``short``: drawn under its
    step id, the name of its scope is enough."""
    mark = STATUS_MARKS[row.status] if row.status is not None else " "
    name = step_name(row, short=short)
    if changed(row):
        name += f" {CHANGED_MARK}"
    parts = [f"{decision_mark(row.decision)} {mark} {name}", plan_text(row), status_text(row), duration(row.duration_s)]
    return "  ".join(p for p in parts if p)


def step_name(row: StepRow, *, short: bool = False) -> str:
    """A step's name in a tree: ``build/fmt [gcc-ninja]``; ``short`` (under its step id): its variant alone."""
    if not short:
        return row.name
    return row.variant if row.variant is not None else row.key.scope.describe()


def action_label(action: Action) -> str:
    return f"{action.name} ⚠" if action.destructive else action.name


def diagnostic_lines(diagnostics: tuple[Shown, ...]) -> list[str]:
    lines = []
    for d in diagnostics:
        lines.append(f"{d.level.value}: {d.message} [{d.code}]")
        if d.hint:
            lines.append(f"  hint: {d.hint}")
    return lines


def has_errors(diagnostics: tuple[Shown, ...]) -> bool:
    return any(d.level is Level.ERROR for d in diagnostics)


def changed(row: StepRow) -> tuple[Setting, ...]:
    """The values of the step's checkout that are not the recipe's."""
    return row.checkout.view.changed if row.checkout is not None and row.checkout.view is not None else ()


def step_title(row: StepRow) -> str:
    """The details' title: the step by its short name (its variant's full id is in its settings)."""
    return row.name + (f": {row.title}" if row.title else "")


def step_sections(row: StepRow) -> list[Section]:
    """What the detail pane shows for a step, by section: the step, its checkout, its log, its problems."""
    step: list[Field] = []
    if row.decision is not None:
        step.append(
            Field("plan", row.decision.describe(), Tone.MUTED if decision_mark(row.decision) != "+" else Tone.NEUTRAL)
        )
    if row.status is not None:
        status = row.status.value
        if row.skip_reason is not None:
            status += f" ({row.skip_reason.describe()})"
        if row.reused_by is not None:
            status += f" (done by {row.reused_by.describe()})"
        if row.duration_s is not None:
            status += f", {duration(row.duration_s)}"
        step.append(Field("status", status, STATUS_TONES[row.status]))
    if row.last is not None:
        step.append(Field("last run", f"{row.last.outcome.value}, run {row.last.run_id}", Tone.MUTED))
    if row.tags:
        step.append(Field("tags", ", ".join(sorted(row.tags))))
    sections = [Section("step", tuple(step))] if step else []
    view = row.checkout.view if row.checkout is not None else None
    if view is not None:
        fields = [_setting(s) for s in view.settings]
        changed_since = row.checkout.changed_on_disk if row.checkout is not None else None
        fields.append(
            Field("on disk", view.on_disk, Tone.WARNING if changed_since else Tone.NEUTRAL, changed_since or "")
        )
        fields.append(Field("next run", view.next_run.text, VERDICT_TONES[view.next_run.verdict]))
        sections.append(Section("checkout", tuple(fields)))
    if row.build is not None:
        fields = [Field(name, value) for name, value in row.build.step.settings()]
        fields.append(Field("on disk", row.build.on_disk))
        sections.append(Section("build", tuple(fields)))
    if row.ran_with:
        used = tuple(
            Field(
                s.name,
                s.value,
                Tone.CHANGED if s.origin != FROM_RECIPE else Tone.NEUTRAL,
                "" if s.origin == FROM_RECIPE else s.origin,
            )
            for s in row.ran_with
        )
        sections.append(Section("the run used", used))
    if row.log_dropped:
        sections.append(
            Section(
                "log", (Field("log", f"the first {row.log_dropped} line(s) are only in the run folder", Tone.MUTED),)
            )
        )
    problems: list[Field] = []
    for d in row.diagnostics:
        problems.append(Field(d.level.value, f"{d.message} [{d.code}]", LEVEL_TONES[d.level]))
        if d.hint:
            problems.append(Field("hint", d.hint, Tone.MUTED, under=True))
    if problems:
        sections.append(Section("problems", tuple(problems)))
    return sections


def _setting(setting: Setting) -> Field:
    tone = Tone.CHANGED if setting.changed else Tone.NEUTRAL
    return Field(setting.name, setting.value, tone, setting.note(), choice=setting.choice)


def step_details(row: StepRow) -> list[str]:
    """The details of a step as text: its title, then a line per field."""
    return [step_title(row), *(f.line() for section in step_sections(row) for f in section.fields)]


def run_line(run: RunView) -> str:
    """The status line of the run."""
    if run.phase is RunPhase.IDLE:
        return "no run yet: choose a profile, then run"
    parts = [f"run {run.run_id or '…'}", f"profile {run.profile}", run.phase.value, duration(run.duration_s)]
    if run.notices:
        parts.append(f"{len(run.notices)} notice(s)")
    return "  ".join(p for p in parts if p)


def selection_sections(rows: Sequence[StepRow]) -> list[tuple[str, list[Section]]]:
    """The details of the selected steps, by step: its title, its sections."""
    return [(step_title(row), step_sections(row)) for row in rows]


def selection_details(rows: Sequence[StepRow]) -> list[str]:
    """The details of the selected steps: one step, or every variant of a step id, one after the other."""
    lines: list[str] = []
    for row in rows:
        lines += ([""] if lines else []) + step_details(row)
    return lines


def common_extras(rows: Sequence[StepRow]) -> tuple[Action, ...]:
    """The extras every selected step has (by name): what a button can run on all of them."""
    if not rows:
        return ()
    return tuple(a for a in rows[0].extras if all(r.action_named(a.name) for r in rows[1:]))


def log_prefix(row: StepRow, shown: Sequence[StepRow]) -> str:
    """Before each log line of a step shown with others: its variant (the variants of one id), else its name (a
    group)."""
    if len(shown) <= 1:
        return ""
    if len({r.key.id for r in shown}) == 1:
        return f"[{step_name(row, short=True)}] "
    return f"[{row.name}] "


def group_line(group: GroupNode, rows: Sequence[StepRow]) -> str:
    """A group: its name, how many steps and how many run, how many in each status (``checkout  6 steps · 4 run
    4 ✔ 1 ▶ 1 ·``)."""
    return _summary(group.group, rows, "steps")


def variants_line(node: TreeNode, rows: Sequence[StepRow]) -> str:
    """A step id over its variants (collapsed): as a group's line (``build/fmt  2 variants · 2 run  1 ✔ 1 ▶``)."""
    return _summary(node.step_id, rows, "variants")


def _summary(name: str, rows: Sequence[StepRow], unit: str) -> str:
    counts: dict[StepStatus, int] = {}
    for row in rows:
        if row.status is not None:
            counts[row.status] = counts.get(row.status, 0) + 1
    marks = " ".join(f"{n} {STATUS_MARKS[status]}" for status, n in counts.items())
    differ = sum(1 for row in rows if changed(row))
    steps = f"{len(rows)} {unit if len(rows) != 1 else unit.removesuffix('s')}"
    if any(row.decision is not None for row in rows):
        steps += f" · {sum(1 for row in rows if isinstance(row.decision, Selected))} run"
    return "  ".join(p for p in (name, steps, marks, f"{differ} changed {CHANGED_MARK}" if differ else "") if p)


def shown_value(rows: Sequence[StepRow], name: str) -> str:
    """The value of a checkout setting (as the next run does it) the selected checkouts share; ``each its own``; empty
    when none has it."""
    found = {s.value for s in _settings(rows, name, defaults=False)}
    return "" if not found else found.pop() if len(found) == 1 else "each its own"


def view_line(run: RunView, viewing: str | None) -> str:
    """The run line, saying when a past run is shown (read only)."""
    return f"past run, read only: {run_line(run)}" if viewing is not None else run_line(run)


class ProblemSource(Enum):
    """Where a problem is seen."""

    PLAN = "plan"
    NEXT_RUN = "next run"
    RUN = "run"
    DISK = "on disk"


@dataclass(frozen=True)
class Problem:
    level: Level
    source: ProblemSource
    message: str
    key: StepKey | None = None
    """Its step; ``None``: the run's or the plan's."""
    code: str = ""
    hint: str | None = None

    def line(self) -> str:
        return f"{self.level.value}: {self.message}" + (f" [{self.code}]" if self.code else "")


@dataclass(frozen=True)
class ProblemStep:
    key: StepKey | None
    label: str
    problems: tuple[Problem, ...]


@dataclass(frozen=True)
class ProblemGroup:
    title: str | None
    """A group of steps; ``None``: steps of no group (and the run's own problems), drawn at the top level."""
    steps: tuple[ProblemStep, ...]


LEVEL_RANK = {Level.INFO: 0, Level.WARNING: 1, Level.ERROR: 2}
LEVEL_FILTERS: tuple[tuple[str, Level], ...] = (
    ("all problems", Level.INFO),
    ("errors and warnings", Level.WARNING),
    ("errors only", Level.ERROR),
)
"""The problems panel's filter: a label, the lowest level shown."""

PROBLEM_MARKS = {Level.ERROR: "✘", Level.WARNING: "⚠", Level.INFO: "ℹ"}


def problems(state: ViewState) -> list[Problem]:
    """Every problem in view: the plan's, the run's, each step's (its diagnostics, a failure, what the next run of
    a checkout will do by the state on disk); each once, the most severe first within a step."""
    found: list[Problem] = []
    seen: set[tuple[object, ...]] = set()

    def add(problem: Problem) -> None:
        identity = (problem.level, problem.code, problem.message, problem.key)
        if identity not in seen:
            seen.add(identity)
            found.append(problem)

    def diagnostic(d: Shown, source: ProblemSource, key: StepKey | None) -> Problem:
        step = getattr(d, "step", None)
        return Problem(d.level, source, d.message, step if step is not None else key, str(d.code), d.hint)

    for planned in state.planned:
        add(diagnostic(planned, ProblemSource.PLAN, None))
    for ran in (*state.run.diagnostics, *state.run.notices):
        add(diagnostic(ran, ProblemSource.RUN, None))
    for row in state.rows.values():
        for own in row.diagnostics:
            add(diagnostic(own, ProblemSource.RUN, row.key))
        if row.status in (StepStatus.FAILED, StepStatus.INTERRUPTED) and not row.diagnostics:
            level = Level.ERROR if row.status is StepStatus.FAILED else Level.WARNING
            add(
                Problem(
                    level, ProblemSource.RUN, row.status.value + (f" ({row.action})" if row.action else ""), row.key
                )
            )
        if row.checkout is not None and row.checkout.changed_on_disk is not None:
            add(Problem(Level.INFO, ProblemSource.DISK, f"changed {row.checkout.changed_on_disk}", row.key))
        view = row.checkout.view if row.checkout is not None else None
        runs = row.decision is None or isinstance(row.decision, Selected)
        if view is not None and runs and view.next_run.verdict is not Verdict.OK:
            level = Level.ERROR if view.next_run.verdict is Verdict.FAILS else Level.WARNING
            add(Problem(level, ProblemSource.NEXT_RUN, f"next run: {view.next_run.text}", row.key))
    return found


def at_least(found: Iterable[Problem], level: Level) -> list[Problem]:
    return [p for p in found if LEVEL_RANK[p.level] >= LEVEL_RANK[level]]


def problem_counts(found: Sequence[Problem]) -> str:
    """``2 errors, 1 warning``; ``no problems``."""
    parts = []
    for level, name in ((Level.ERROR, "error"), (Level.WARNING, "warning"), (Level.INFO, "notice")):
        n = sum(1 for p in found if p.level is level)
        if n:
            parts.append(f"{n} {name}{'s' if n > 1 else ''}")
    return ", ".join(parts) or "no problems"


def problem_groups(state: ViewState, found: Sequence[Problem]) -> list[ProblemGroup]:
    """The problems by group and step in the order of the tree; the run's own first. A step with none is left out."""
    by_key: dict[StepKey | None, list[Problem]] = {}
    for problem in found:
        by_key.setdefault(problem.key, []).append(problem)

    def ordered(problems: list[Problem]) -> tuple[Problem, ...]:
        return tuple(sorted(problems, key=lambda p: -LEVEL_RANK[p.level]))

    def steps(node: TreeNode) -> list[ProblemStep]:
        return [ProblemStep(k, k.describe(), ordered(by_key[k])) for k in node.keys if k in by_key]

    groups: list[ProblemGroup] = []
    if None in by_key:
        groups.append(ProblemGroup(None, (ProblemStep(None, "the run", ordered(by_key[None])),)))
    for item in state.tree:
        match item:
            case GroupNode():
                inside = [s for node in item.nodes for s in steps(node)]
                if inside:
                    groups.append(ProblemGroup(item.group, tuple(inside)))
            case TreeNode():
                alone = steps(item)
                if alone:
                    groups.append(ProblemGroup(None, tuple(alone)))
            case _:  # pragma: no cover - mypy proves every item is matched
                assert_never(item)
    return groups


SHOWN_PATHS = 200
"""The most paths or commits of one list in the details of a kept checkout; the rest counted."""

DISCARD_WARNING = (
    "These checkouts hold work found nowhere else: changed files, new files, commits on no branch or tag of their "
    "remote. Tick one to delete it too: its work is lost, and that cannot be undone."
)


def _counted(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def kept_counts(kept: Kept) -> str:
    """``2 modified, 1 untracked, 3 commits only here``; else why it is kept."""
    parts = []
    if kept.modified:
        parts.append(_counted(len(kept.modified), "modified file"))
    if kept.untracked:
        parts.append(_counted(len(kept.untracked), "untracked file"))
    if kept.commits:
        parts.append(_counted(len(kept.commits), "commit") + " only here")
    return ", ".join(parts) or kept.why


def kept_details(kept: Kept, workspace: Path) -> list[str]:
    """The lists of a kept checkout, each capped (``… and 1234 more``): for a window of its own, never inline."""
    lines = [f"{(workspace / kept.path).as_posix()}: {kept_counts(kept)}"]
    for title, items in (
        ("modified", kept.modified),
        ("untracked (a new folder: the folder)", kept.untracked),
        ("commits on no branch or tag of its remote, the newest first", kept.commits),
    ):
        if not items:
            continue
        lines += ["", f"{title}:"]
        lines += [f"  {item}" for item in items[:SHOWN_PATHS]]
        if len(items) > SHOWN_PATHS:
            lines.append(f"  … and {len(items) - SHOWN_PATHS} more")
    return lines


# --- the shells' words: labels, tooltips, titles; the same in the TUI and the GUI ---

APP = "csorchestrator"


def window_title(recipe: str) -> str:
    return f"{APP}: {recipe}"


RUN = "Run"
STOP = "Stop"
FOLLOW = "Follow"
FOLLOW_TIP = "the selection follows the running step"
ONLY_RUNNING = "Only what runs"
ONLY_RUNNING_TIP = "the steps the profile runs, the others hidden"
PROFILE = "Profile"
PROFILE_TIP = "edit, save, copy, rename or delete the current profile, or make a new one"
PROFILE_PICKER = "profile"
CLEAN = "Clean"
CHOICES = "Choices"
CHOICES_TIP = "the choices of every checkout"
SHOW = "show"
LIVE_RUN = "live run"
REPORT = "Report"
REPORT_TIP = "the run shown as Markdown, to paste in an issue or a message: what failed first, then its steps"
COPY_MARKDOWN = "Copy as Markdown"
SAVE_MARKDOWN = "Save as Markdown…"
SAVE_MARKDOWN_TITLE = "Save the run's report"
MARKDOWN_FILES = "Markdown (*.md)"
REPORT_COPIED = "copied: the run's report"
PROBLEMS = "Problems"
SELECT_A_STEP = "select a step"
RETRY = "Retry"
YES, NO, OK, CANCEL, STAY, CLOSE = "Yes", "No", "OK", "Cancel", "Stay", "Close"
STEP_COLUMNS = ("step", "runs", "status", "time")
DETAIL_COLUMNS = ("", "value", "from")
PROBLEM_COLUMNS = ("problem", "seen in", "code")
STEPS_TAB = "Steps"
GRAPH_TAB = "Graph"
GRAPH_TIP = "each repository below the ones it depends on (its checkout and builds); click one to select its steps"
NEEDS_ARROW = "←"


def menu(label: str) -> str:
    """A menu shown as a picker (the TUI): its prompt."""
    return f"{label}…"


CONFIGURATIONS = "on:"
"""Before the configurations of the selected steps' actions."""


def configuration_tip(configuration: Configuration) -> str:
    return f"Retry and the actions of the selection run on {configuration.name}; off: skipped (for this session)"


VARIANTS_TAB = "Variants"
NO_VARIANTS = "the recipe has no build variants"
PROVIDERS_TAB = "Providers"
PROVIDERS_TIP = "the providers' variants taken that are not the build variant's own: which, why, from where"
PICK_COLUMNS = ("variant", "why", "provider's variant taken", "from")
NO_PICKS = "every provider's packages are of the build variant's own (or no provide step has run)"
NO_PROVIDERS = "the recipe has no providers"


def providers_tab(picks: Sequence[ProviderPick]) -> str:
    """The tab's name, with how many picks are not exact (``Providers [2]``)."""
    return f"{PROVIDERS_TAB} [{len(picks)}]" if picks else PROVIDERS_TAB


def pick_columns(pick: ProviderPick, state: ViewState) -> tuple[str, str, str, str]:
    """A pick as the summary shows it: the consumer's variant (short), why, what was taken, the trail."""
    note = pick.note
    return step_name(state.row(pick.key), short=True), note.why, note.taken, note.trail


def pick_line(pick: ProviderPick, state: ViewState) -> str:
    """A pick on one line (the TUI): ``gcc-ninja: another generator · tpbl 1.0.0: <variant> · from the recipe``."""
    variant, why, taken, trail = pick_columns(pick, state)
    return f"{variant}: " + " · ".join(part for part in (why, taken, trail and f"from {trail}") if part)


VARIANTS_TIP = "the recipe's variants: on or off for this session's runs (the profile is not changed); why the others \
do not run on this host"
VARIANT_COLUMNS = ("variant", "steps", "here")


def variants_tab(view: VariantsView) -> str:
    """The tab's name, with how many variants are on (``Variants 2/20``)."""
    return f"Variants {sum(1 for r in view.rows if r.on)}/{len(view.rows)}"


def variant_here(row: VariantRow) -> str:
    if isinstance(row.why, Unrunnable):
        return row.why.describe()
    if isinstance(row.why, OffByDefault):
        return "on (for this session)" if row.on else row.why.describe()
    return "runs" if row.on else "off (for this session)"


def variant_steps(rows: Sequence[StepRow]) -> str:
    """A variant's steps: how many, how many run, how many in each status (``21 steps · 21 run  15 ✔ 1 ✘``)."""
    return _summary("", rows, "steps")


def variant_tone(row: VariantRow) -> Tone:
    return Tone.NEUTRAL if row.on else Tone.MUTED


def variant_tip(row: VariantRow) -> str:
    if isinstance(row.why, Unrunnable):
        return f"{row.variant.name}: not on this host ({row.why.describe()})"
    default = f"; {row.why.describe()}" if isinstance(row.why, OffByDefault) else ""
    return f"{row.variant.name}: on, the runs build it; off, its steps are skipped (for this session){default}"


def retry_tip(rows: Sequence[StepRow]) -> str:
    what = "the step" if len(rows) == 1 else f"its {len(rows)} steps"
    return f"run {what} again, the default action"


def run_choice(run: RecordedRun) -> str:
    """A past run in the run picker."""
    return f"{run.run_id[:19]}  {run.profile}  {run.state.value}"


def report_file(project: str, run: RunView) -> str:
    """The name proposed for the saved report of ``run``."""
    return f"{project}-{run.run_id}.md"


def problems_title(found: Sequence[Problem]) -> str:
    return f"{PROBLEMS}: {problem_counts(found)}"


def problem_tip(problem: Problem) -> str:
    """A problem in full: its message, its hint."""
    return "\n".join(p for p in (problem.message, problem.hint and f"hint: {problem.hint}") if p)


def problem_where(problem: Problem) -> str:
    """After a problem's message: where it is seen, its code."""
    return f"  {problem.source.value}" + (f" [{problem.code}]" if problem.code else "")


KEY_HELP = {
    "run": "run",
    "stop": "stop",
    "retry": "retry",
    "follow": "follow",
    "only_running": "only running",
    "problems": "problems",
    "graph": "graph",
    "variants": "variants",
    "providers": "providers",
    "reread": "re-read",
    "quit": "quit",
    "cancel": "cancel",
    "stay": "stay",
    "add": "add",
    "remove": "remove",
    "save": "save",
    "save_as": "save as",
    "open_project": "open",
    "move_workspace": "workspace",
    "copy_path": "copy path",
    "open": "open",
    "forget": "forget",
}
"""What a key does (the TUI's footer), by its action."""

DISCARD_TITLE = "Local work would be lost"
KEEP_REST = "Keep them, clean the rest"
CANCEL_CLEAN = "Cancel the clean"
DETAILS = "Details…"
OPEN_FOLDER = "Open folder"


def delete_ticked(n: int) -> str:
    """The button deleting the ticked checkouts too."""
    return f"Delete the {n} ticked too" if n else "Delete the ticked ones too"


NODE_TONES = (Tone.BAD, Tone.ACTIVE, Tone.WARNING, Tone.NEUTRAL, Tone.GOOD, Tone.MUTED)
"""A node's colour: the first of its steps' tones in this order (one failed: the node failed; all done: done)."""


def node_rows(state: ViewState, node: Node) -> list[StepRow]:
    """A node's steps that are drawn (the variants on)."""
    return [state.row(k) for k in node.keys if state.in_view(k)]


def node_tone(rows: Sequence[StepRow]) -> Tone:
    tones = {tone(row) for row in rows}
    return next((t for t in NODE_TONES if t in tones), Tone.MUTED)


def graph_box(node: Node, rows: Sequence[StepRow]) -> tuple[str, str]:
    """A node of the graph: its name (marked when a checkout of it differs from the last run), then its steps: how
    many, how many run, how many in each status."""
    name = node.name + (f" {CHANGED_MARK}" if any(changed(row) for row in rows) else "")
    return name, _summary("", rows, "steps")


def node_tip(graph: Graph, name: str) -> str:
    """A node's dependencies, both ways: ``fmt: depends on —; needed by: fmt-eigen, spdlog``."""
    needs = ", ".join(graph.needs.get(name, ())) or "—"
    by = ", ".join(graph.needed_by(name)) or "—"
    common = f"; and on {COMMON_MARK} ({', '.join(graph.common)})" if graph.common else ""
    return f"{name}\ndepends on: {needs}{common}\nneeded by: {by}"


@dataclass(frozen=True)
class GraphLine:
    """A line of the graph as text (the TUI): the number of its layer on the first one, its node and its steps, the
    nodes it depends on."""

    layer: str
    keys: tuple[StepKey, ...]
    text: str
    needs: str
    tone: Tone


def graph_lines(state: ViewState) -> list[GraphLine]:
    """The graph a node per line, under the number of its layer, with the nodes it depends on."""
    graph = state.graph
    boxes = {name: graph_box(node, node_rows(state, node)) for name, node in graph.nodes.items()}
    width = max((len(f"{name}  {steps}") for name, steps in boxes.values()), default=0)
    lines: list[GraphLine] = []

    def add(layer: str, name: str) -> None:
        node = graph.nodes[name]
        needs = ", ".join(graph.needs[name])
        shown, steps = boxes[name]
        lines.append(
            GraphLine(
                layer=layer,
                keys=tuple(k for k in node.keys if state.in_view(k)),
                text=f"{shown}  {steps}".ljust(width),
                needs=f"{NEEDS_ARROW} {needs}" if needs else "",
                tone=node_tone(node_rows(state, node)),
            )
        )

    for number, layer in enumerate(graph.layers, start=1):
        for i, name in enumerate(layer):
            add(str(number) if i == 0 else "", name)
    if graph.standalone:  # a line of their title (no steps: a click on it selects nothing), then theirs
        lines.append(GraphLine(layer="", keys=(), text=f"{STANDALONE}:", needs="", tone=Tone.MUTED))
        for name in graph.standalone:
            add("", name)
    return lines


GRAPH_STATUS_SAMPLE = "99 steps · 99 run  99 ✔ 9 ▶"
"""The widest status line a box of the graph makes room for."""
DEPENDENCIES_ONLY = "Only dependencies"
DEPENDENCIES_ONLY_TIP = "leave out the repositories that depend on none and that none depends on"


# --- the profile editor ---

EDITOR_RECIPE = "The recipe"
EDITOR_RECIPE_TIP = "● runs, ◐ runs in some variants, ○ does not run; in brackets: the wider selection running it"
EDITOR_PROFILE = "The profile runs"
EDITOR_FILTER = "filter: a step, group, tag or variant"
EDITOR_ADD = "Add →"
EDITOR_ADD_TIP = "the lines picked in the recipe run by the profile: groups, steps, steps in one variant, tags"
EDITOR_REMOVE = "← Remove"
EDITOR_REMOVE_TIP = "the selection picked out of the profile, whole (a tag: every step it picks)"
EDITOR_SAVE = "Save"
EDITOR_SAVE_AS = "Save as…"
EDITOR_CANCEL = "Cancel"
EDITOR_ACTIONS = "actions:"
EDITOR_CONFIGURATIONS = "configurations:"
EDITOR_VARIANTS = "variants:"
EDITOR_DEFAULT_ACTION = "default"
EDITOR_DEFAULT_ACTION_TIP = "each step's default action (the standard workflow)"
EDITOR_NOTHING_PICKED = "pick a selection to change its actions, configurations and variants"
EDITOR_NAME_PROMPT = "The profile, named:"
TAGS_HEADING = "tags"
COVERAGE_MARKS = {Coverage.ALL: "●", Coverage.SOME: "◐", Coverage.NONE: "○"}


def editor_title(state: EditorState) -> str:
    if state.name is None:
        return "New profile"
    return f"Profile {state.name}" + (f" {CHANGED_MARK}" if state.changed else "")


def recipe_line_text(line: RecipeLine) -> str:
    """``  ● build/fmt (tag 'libs')``: indented, marked, the wider selections running it in brackets."""
    if line.kind is LineKind.TAGS:
        return TAGS_HEADING
    name = f"tag {line.name}" if line.kind is LineKind.TAG else line.name
    wider = f"  ({', '.join(t.describe() for t in line.by)})" if line.by else ""
    return "  " * line.depth + f"{COVERAGE_MARKS[line.runs]} {name}{wider}"


def recipe_line_tone(line: RecipeLine) -> Tone:
    """A line the profile does not run, and the tags' heading, dimmed."""
    return Tone.MUTED if line.runs is Coverage.NONE or line.kind is LineKind.TAGS else Tone.NEUTRAL


def profile_line_text(state: EditorState, line: ProfileLine) -> str:
    """A selection (``selection_line``), or a line of the recipe it runs, indented under it."""
    if line.line is None:
        return selection_line(state.selections[line.selection], state.variant_names)
    return "  " * line.line.depth + f"{COVERAGE_MARKS[line.line.runs]} {line.line.name}"


def profile_line_tone(line: ProfileLine) -> Tone:
    """The lines under a selection, dimmed: what it runs, not something to edit."""
    return Tone.NEUTRAL if line.line is None else Tone.MUTED


def target_text(target: Target, variant_names: Mapping[str, str] | None = None) -> str:
    """What a selection picks; a step in one variant by the variant's short name, when given."""
    match target:
        case TagTarget(tag=tag):
            return f"tag {tag}"
        case GroupTarget(group=group):
            return f"group {group}"
        case AllSteps():
            return "every step"
        case KeyTarget(key=key) if variant_names:
            names = [variant_names.get(v.name, v.name) for v in sorted(key.scope.variants(), key=lambda v: v.name)]
            return f"{key.id} [{', '.join(names)}]"
        case _:
            return target.describe().removeprefix("step ").strip("'")


def selection_line(selection: Selection, variant_names: Mapping[str, str] | None = None) -> str:
    """``tag libs · build, install · debug · in gcc``: what a selection picks, runs, on what, where (the variants by
    their short names, when given)."""
    shown = variant_names or {}
    parts = [target_text(selection.target, shown)]
    match selection.actions:
        case NamedActions(names=names):
            parts.append(", ".join(names))
        case DefaultAction():
            parts.append("default action")
    if isinstance(selection.configurations, OnlyConfigurations):
        parts.append(", ".join(c.name for c in sorted(selection.configurations.configurations)))
    for variant_filter in selection.variants:
        match variant_filter:
            case OnlyVariants(names=variants):
                parts.append("in " + ", ".join(sorted(shown.get(v, v) for v in variants)))
            case OnlyCompilers(compilers=compilers):
                parts.append("compilers " + ", ".join(sorted(c.value for c in compilers)))
    return " · ".join(parts)


def variant_toggle(state: EditorState, variant: str) -> str:
    return state.variant_names.get(variant, variant)


def action_toggle(value: str | None) -> str:
    return EDITOR_DEFAULT_ACTION if value is None else value


# --- the start screen ---

START_TITLE = "Open a project"
START_RECENT = "Recent projects"
START_NONE = "no project opened yet"
START_OPEN = "Open"
START_OPEN_TIP = "the recent project picked, in its workspace"
START_FORGET = "Forget"
START_FORGET_TIP = "the recent project picked out of the list (nothing deleted)"
START_SCRIPT = "Open a project script…"
START_SCRIPT_TIP = "a project script (with create_recipe()), in its workspace or in the folder below"
START_SCRIPT_FIELD = "the project script: its path"
START_WORKSPACE_FIELD = "its workspace: a folder (empty: _csw in the project folder)"
START_OPEN_SCRIPT = "Open the script"
START_FOLDER = "Open a workspace…"
START_FOLDER_TIP = "a workspace made before: the project it was made from"
START_OPEN_FOLDER = "Open the workspace"
SCRIPT_DIALOG = "A project script"
SCRIPT_FILTER = "Python scripts (*.py)"
WORKSPACE_DIALOG = "A workspace"
FILE_MENU = "File"
OPEN_OTHER = "Open…"
OPEN_RECENT = "Open recent"
SWITCHING_PROJECT = "opening another project"
WORKSPACE_MENU = "Workspace"
MOVE_WORKSPACE = "Move to another folder…"
MOVE_WORKSPACE_TIP = "it starts empty there: what it holds now is deleted (asked first)"
WORKSPACE_HOME = "Back in the project folder"
MOVE_WORKSPACE_DIALOG = "The workspace's new folder (empty, or new)"
MOVE_PROMPT = "the workspace's new folder (empty, or new): it starts empty there, what it holds now deleted"
MOVE_THERE = "Move there"


# --- the places, opened in the developer's tools ---

OPEN_MENU = "Open"
OPEN_TIP = "the step's folders: in the file manager, a terminal, VS Code, the IDE; or their path copied"
PROJECT_FOLDERS = "Open a folder"
COPY_PATH = "Copy the path"
COPY_MENU = "Copy a path…"
PLACE_NAMES = {
    PlaceKind.PROJECT: "the project",
    PlaceKind.WORKSPACE: "the workspace",
    PlaceKind.SOURCES: "sources",
    PlaceKind.BUILD: "build",
    PlaceKind.INSTALL: "install",
    PlaceKind.DEPLOY: "deploy",
    PlaceKind.OUTPUT: "output",
}
TOOL_LABELS = {
    Tool.FOLDER: "In the file manager",
    Tool.TERMINAL: "In a terminal",
    Tool.VSCODE: "In VS Code",
    Tool.IDE: "The IDE's solution",
}


def place_line(place: OpenPlace) -> str:
    """``build (debug)  ~/src/x/_csw/build/…``, ``(not there yet)`` when it is not."""
    name = PLACE_NAMES[place.kind] + (f" ({place.configuration.name})" if place.configuration is not None else "")
    return f"{name}  {_home(place.path)}" + ("" if place.there else "  (not there yet)")


def copied(path: Path) -> str:
    return f"copied: {path}"


def workspace_where(place: Place | None, workspace: Path) -> str:
    """``_csw in /mnt/big/project``, ``_csw in the project folder``; a workspace given apart: its path."""
    if place is None:
        return f"{_home(workspace)} (given apart from the project)"
    where = _home(place.real) if place.linked else "the project folder"
    return f"{place.link.name} in {where}"


def recent_line(row: RecentRow) -> str:
    """``csImgTracker  ~/src/csImgTracker``, ``→ /mnt/big/csImgTracker`` when its workspace is not the project's
    ``_csw``, and what is missing."""
    entry = row.entry
    folder = entry.script.parent
    where = "" if entry.workspace == folder / STANDALONE_WORKSPACE else f"  → {_home(entry.workspace)}"
    missing = (
        "  (the project script is not there)"
        if not row.script_there
        else "  (the workspace is made again)"
        if not row.workspace_there
        else ""
    )
    return f"{folder.name}  {_home(folder)}{where}{missing}"


def _home(path: Path) -> str:
    """``~/…`` for a path in the developer's home."""
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


def recent_tone(row: RecentRow) -> Tone:
    return Tone.NEUTRAL if row.openable else Tone.MUTED
