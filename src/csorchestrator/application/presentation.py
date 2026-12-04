"""How the shells write the view-model's state: the same words and marks in the TUI and the GUI, without a toolkit."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import assert_never

from csorchestrator.application.checkouts import Setting, Verdict
from csorchestrator.application.view_model import (
    GroupNode,
    RunPhase,
    RunView,
    Shown,
    StepRow,
    StepStatus,
    TreeNode,
    ViewState,
)
from csorchestrator.domain.checkout import CheckoutMode
from csorchestrator.domain.diagnostic import Level
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Decision, Reused, Selected, Skipped
from csorchestrator.domain.step import Action
from csorchestrator.engine.clean import Area, Kept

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

    def line(self) -> str:
        return ("  " if self.under else "") + f"{self.name}: {self.value}" + (f" ({self.note})" if self.note else "")


@dataclass(frozen=True)
class Section:
    title: str
    fields: tuple[Field, ...]


RECIPE_VALUE = "recipe"
"""An option's value: the recipe's value of each selected checkout, over every other choice."""

Option = CheckoutMode | int | str | None
"""A choice of the mode or depth boxes: a value, ``RECIPE_VALUE``, or ``None`` (the default: no choice here)."""

STEP_MODES: tuple[tuple[str, CheckoutMode], ...] = tuple((f"mode: {m.value}", m) for m in CheckoutMode)
STEP_DEPTHS: tuple[tuple[str, int], ...] = (("depth: the full history", 0), ("depth: the last commit", 1))
"""The values the boxes offer after the default and the recipe's (depth ``0``: the full history)."""


def mode_options(rows: Sequence[StepRow]) -> list[tuple[str, Option]]:
    """The mode box of the selected checkouts: the default (no choice here: as the profile, the developer's file or
    the recipe say), the recipe's, then each mode, over every other choice."""
    return [(_default_label(rows, "mode"), None), (_recipe_label(rows, "mode"), RECIPE_VALUE), *STEP_MODES]


def depth_options(rows: Sequence[StepRow]) -> list[tuple[str, Option]]:
    """The depth box, as ``mode_options``."""
    return [(_default_label(rows, "depth"), None), (_recipe_label(rows, "depth"), RECIPE_VALUE), *STEP_DEPTHS]


def _settings(rows: Sequence[StepRow], name: str, *, defaults: bool) -> list[Setting]:
    views = [(r.checkout.defaults if defaults else r.checkout.view) for r in rows if r.checkout is not None]
    return [s for v in views if v is not None for s in v.settings if s.name == name]


def _default_label(rows: Sequence[StepRow], name: str) -> str:
    """``mode: default (update, recipe)``: what no choice here gives, and from where; ``(each its own)``."""
    found = {(s.value, s.origin.where) for s in _settings(rows, name, defaults=True)}
    if len(found) != 1:
        return f"{name}: default (each its own)"
    ((value, where),) = found
    return f"{name}: default ({value}, {where})"


def _recipe_label(rows: Sequence[StepRow], name: str) -> str:
    """``mode: update [recipe]``; ``[recipe] each its own``."""
    found = {s.recipe if s.recipe is not None else s.value for s in _settings(rows, name, defaults=False)}
    return f"{name}: {found.pop()} [recipe]" if len(found) == 1 else f"{name}: [recipe] each its own"


PROFILE_ACTIONS: tuple[tuple[str, str, str], ...] = (
    ("save", "Save", "the choices made here saved in the current profile (one of yours)"),
    ("save-as", "Save as…", "the current profile with the choices made here, as a new profile"),
    ("duplicate", "Duplicate…", "a copy of the current profile as it is saved, under another name"),
    ("rename", "Rename…", "another name for the current profile (one of yours)"),
    ("delete", "Delete…", "the current profile deleted from cs-workspace.local.toml (one of yours)"),
    ("discard", "Discard the choices", "the choices made here dropped: the profile as it is saved"),
)
"""The Profile menu: a value, a label, a tooltip."""


def profile_actions(state: ViewState) -> tuple[tuple[str, str, str], ...]:
    """The Profile menu's entries that apply now: Save, Rename and Delete for one's own profile, Save and Discard
    when there are choices to save."""
    usable = {
        "save": state.own and state.unsaved,
        "save-as": True,
        "duplicate": True,
        "rename": state.own,
        "delete": state.own,
        "discard": state.unsaved,
    }
    return tuple(a for a in PROFILE_ACTIONS if usable[a[0]])


def leave_question(state: ViewState, leaving: str) -> str:
    """Before leaving a profile (``leaving``: ``switching to profile x``, ``quitting``) with choices not saved."""
    name = state.profile or "all"
    where = "Save keeps them in it, " if state.own else f"{name} is not one of yours: "
    return (
        f"The choices made here are not saved in profile {name}. {where}Save as… makes a new profile of them, "
        f"Discard drops them; then {leaving}."
    )


UNDO_HERE = ("undo", "Undo here", "take back the choices made here: as the profile and the developer's file say")
TO_RECIPE = ("recipe", "Recipe values", "the recipe's ref, depth, mode and folder, over every other choice")
RESETS = (UNDO_HERE, TO_RECIPE)
"""The two resets of the choices, for the selection and for every checkout: a value, a label, a tooltip."""

CLEAN_CHOICES: tuple[tuple[str, str, Area | None], ...] = (
    ("history", "the run history", None),
    ("src", "the checkouts (src)", Area.SRC),
    ("all", "the workspace, the run history kept", Area.ALL),
)
"""The shells' Clean menu: a value, its label, the area (``None``: the run history)."""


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
    return STATUS_TONES[row.status] if row.status is not None else Tone.MUTED


def row_line(row: StepRow, *, short: bool = False) -> str:
    """One line per step: decision, status mark, name, status, duration. ``short``: drawn under its step id, the
    name of its scope is enough."""
    mark = STATUS_MARKS[row.status] if row.status is not None else " "
    name = row.key.scope.describe() if short else row.label
    if changed(row):
        name += f" {CHANGED_MARK}"
    parts = [f"{decision_mark(row.decision)} {mark} {name}", status_text(row), duration(row.duration_s)]
    return "  ".join(p for p in parts if p)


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
    return row.label + (f": {row.title}" if row.title else "")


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
    if row.ran_with:
        used = tuple(
            Field(
                s.name,
                s.value,
                Tone.CHANGED if s.origin != "recipe" else Tone.NEUTRAL,
                "" if s.origin == "recipe" else s.origin,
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
    return Field(setting.name, setting.value, Tone.CHANGED if setting.changed else Tone.NEUTRAL, setting.note())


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
        return f"[{row.key.scope.describe()}] "
    return f"[{row.label}] "


def group_line(group: GroupNode, rows: Sequence[StepRow]) -> str:
    """A group: its name, how many steps, how many in each status (``checkout  6 steps  4 ✔ 1 ▶ 1 ·``)."""
    counts: dict[StepStatus, int] = {}
    for row in rows:
        if row.status is not None:
            counts[row.status] = counts.get(row.status, 0) + 1
    marks = " ".join(f"{n} {STATUS_MARKS[status]}" for status, n in counts.items())
    differ = sum(1 for row in rows if changed(row))
    return "  ".join(
        p for p in (group.group, f"{len(rows)} steps", marks, f"{differ} changed {CHANGED_MARK}" if differ else "") if p
    )


def chosen_mode(rows: Sequence[StepRow]) -> CheckoutMode | None:
    """The mode chosen here for every selected checkout, when it is the same for all."""
    chosen = {r.checkout.chosen for r in rows if r.checkout is not None}
    return chosen.pop() if len(chosen) == 1 else None


def chosen_depth(rows: Sequence[StepRow]) -> int | None:
    """The depth chosen here for every selected checkout, when it is the same for all."""
    chosen = {r.checkout.chosen_depth for r in rows if r.checkout is not None}
    return chosen.pop() if len(chosen) == 1 else None


def chosen_ref(rows: Sequence[StepRow]) -> str:
    """The ref chosen here for every selected checkout, when it is the same for all; else empty."""
    chosen = {r.checkout.chosen_ref for r in rows if r.checkout is not None}
    return (chosen.pop() or "") if len(chosen) == 1 else ""


def chosen_path(rows: Sequence[StepRow]) -> str:
    """One's own checkout chosen here, for the one selected checkout; else empty (one folder is one checkout)."""
    if len(rows) != 1 or rows[0].checkout is None or rows[0].checkout.chosen_path is None:
        return ""
    return str(rows[0].checkout.chosen_path)


CHOICE_FIELDS = {"ref": "ref", "depth": "depth", "mode": "mode", "folder": "path", "your own checkout": "path"}
"""The checkout fields a UI edits where they are shown, and the choice each one is."""


def shown_value(rows: Sequence[StepRow], name: str) -> str:
    """The value of a checkout setting (as the next run does it) the selected checkouts share; ``each its own``; empty
    when none has it."""
    found = {s.value for s in _settings(rows, name, defaults=False)}
    return "" if not found else found.pop() if len(found) == 1 else "each its own"


def known_refs(rows: Sequence[StepRow]) -> tuple[str, ...]:
    """The branches and tags the selected checkouts know: what the ref field suggests."""
    return tuple(sorted({ref for r in rows if r.checkout is not None for ref in r.checkout.known_refs}))


def checkout_keys(rows: Iterable[StepRow]) -> tuple[StepKey, ...]:
    """The checkouts among ``rows``: what the plan-wide choices apply to."""
    return tuple(r.key for r in rows if r.checkout is not None)


def all_checkouts(rows: Sequence[StepRow]) -> bool:
    return bool(rows) and all(r.checkout is not None for r in rows)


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
    """The problems by group and step in the recipe's order; the run's own first. A step with none is left out."""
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
