"""The view-model of a run (B18): plain Python, no UI toolkit. It folds the events of a run into a state the TUI and
the GUI only draw, and offers the commands they call: run a profile, stop, retry a step, run an extra of a step.

Threads: the events come from the run's worker thread. The view-model is thread-safe and never calls a UI toolkit;
it tells its UI that something changed by calling ``wake`` (from any thread, the caller's included), once until the
UI takes the changes (``take_changes``, on its own thread): a run printing thousands of lines costs a few wakes, not
one per line. The changes name what changed (the run, a step, the new lines of a step's log), so that a UI redraws a
row, not the tree.

Questions are the UI's: a command that needs a confirmation (a destructive action) returns a ``Confirm`` with the
question; the UI asks it and calls ``go()`` on a yes. The view-model never decides for the user.

The tree is in the order the steps run (``plan.run_order``): the variants of a step id under it, and consecutive
steps of one group (more than one) under the group. The mode of the checkouts is chosen here for the session, per
checkout (a group: all of its checkouts), over the profile's and the developer's file; each checkout's row says how
the next run does it, and how it is on disk (read again after each run).

The selection is the view-model's too: the first step from the start, then the developer's (``select``); while the
run is followed (``set_follow``, and every ``run``), the step that started last, told to the UI as a change.

The last outcome of each step comes from the history of the runs: display only, never used to decide (B17). A past
run can be shown instead of the live one (``view``): its steps, diagnostics and logs, read from its run folder; every
command is refused meanwhile (read only), the live run goes on behind it.
"""

import dataclasses
import threading
import traceback
from collections import deque
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, StrEnum
from pathlib import Path
from typing import Any, assert_never

from csorchestrator.application.builds import BuildState, build_states
from csorchestrator.application.checkouts import (
    CheckoutState,
    CheckoutView,
    ChoiceField,
    Origin,
    checkout_states,
    checkout_view,
    depth_text,
    describe_state,
)
from csorchestrator.application.graph import Graph, dependency_graph
from csorchestrator.application.report import markdown
from csorchestrator.application.session import Session, destructive_actions
from csorchestrator.application.variant_names import short_variant_names
from csorchestrator.domain.checkout import Checkout, CheckoutChoice, CheckoutMode, chosen_by
from csorchestrator.domain.claims import Folder
from csorchestrator.domain.configuration import EVERY_CONFIGURATION, Configuration, OnlyConfigurations
from csorchestrator.domain.cscmake_build import CsCMakeBuild, FromCheckout
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.events import (
    RunEvent,
    RunFinished,
    RunNotice,
    RunStarted,
    Status,
    StepFinished,
    StepOutput,
    StepReused,
    StepSkipped,
    StepStarted,
    Stream,
)
from csorchestrator.domain.host import HostVerdict, OffByDefault, Unrunnable
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Decision, Plan, Selected, SkipReason, run_order
from csorchestrator.domain.profile import (
    ALL,
    DEFAULT,
    ActionChoice,
    KeyTarget,
    NamedActions,
    Profile,
    Selection,
)
from csorchestrator.domain.provide_step import PROVIDE_ID
from csorchestrator.domain.providing import PickedNote, ProvidingCode, read_picked
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import Variant
from csorchestrator.domain.step import Action, Step
from csorchestrator.domain.workspace import STANDALONE_WORKSPACE
from csorchestrator.engine.clean import Area, CleanPlan, Kept, delete_aside, move_aside_plan, plan_clean
from csorchestrator.engine.executor import RunningExecution
from csorchestrator.engine.guard import internal_error, write_bug_report
from csorchestrator.engine.history import (
    RecordedDiagnostic,
    RecordedRun,
    RecordedSetting,
    RecordedStep,
)
from csorchestrator.engine.move_workspace import MovePlan, apply_move, place_of, plan_move
from csorchestrator.engine.move_workspace import Place as WorkspacePlace
from csorchestrator.engine.profiles import LOCAL_FILE, Available, find_profile
from csorchestrator.engine.run_record import FROM_RECIPE, RunState, StepOutcome
from csorchestrator.foundation.files import write_text_atomic
from csorchestrator.foundation.process import start_detached
from csorchestrator.toolbox.opener import Tool, launch_for

LOG_LINES = 10_000
"""The lines of a step's log kept in memory; the whole log is in the run folder."""

Wake = Callable[[], None]


class FromRecipe(Enum):
    """An option of a choice: the recipe's value of each selected checkout, over every other choice."""

    VALUE = FROM_RECIPE


RECIPE_OPTION = FromRecipe.VALUE

Option = CheckoutMode | int | FromRecipe | None
"""An option of the mode or depth of the selected checkouts: a value, ``RECIPE_OPTION``, or ``None`` (no choice
here: as the profile, the developer's file or the recipe say)."""

DEPTHS = (0, 1)
"""The depths offered after the default and the recipe's (``0``: the full history)."""


class Reset(Enum):
    """A reset of the choices of checkouts."""

    UNDO = "undo"
    """The choices made here taken back: as the profile and the developer's file say."""
    DEFAULTS = "defaults"
    """The step no longer edited: its choices made here taken back and its entry taken out of the profile being
    edited (saved with it); the recipe, then the developer's file (``[repos.<id>]``)."""


class FormPlace(Enum):
    """Where the choices of the selection are shown."""

    ROWS = "rows"
    """One checkout: each editor on the row of the value it changes."""
    GROUP = "group"
    """Several: the editors in a group of their own, before the steps."""


@dataclass(frozen=True, kw_only=True)
class ChoicesForm:
    """The choices of the selected checkouts, as both UIs show them: which editors, where, their current values.
    A text editor (ref, path) is filled with ``text`` when the selection changes, never while typed in."""

    keys: tuple[StepKey, ...]
    place: FormPlace
    fields: tuple[ChoiceField, ...]
    """The editors, in this order; one's own folder only for one step id (one folder is one checkout)."""
    enabled: bool
    """False while a run goes on."""
    mode: CheckoutMode | None
    """The mode chosen here for every selected checkout, when it is the same for all."""
    depth: int | None
    """The same for the depth."""
    ref: str
    """The ref chosen here for every selected checkout, when it is the same for all; else empty."""
    path: str
    """One's own checkout chosen here, for one checkout; else empty."""
    workspace: bool = False
    """The workspace's folder chosen here for every selected checkout, over one's own checkout (session only: the
    developer's file is over every profile)."""
    refs: tuple[str, ...]
    """The branches and tags the selected checkouts know: what the ref editor suggests."""

    def options(self, choice: ChoiceField) -> tuple[Option, ...]:
        """A picker's options: the default, the recipe's, then each value, over every other choice."""
        match choice:
            case ChoiceField.MODE:
                return (None, RECIPE_OPTION, *CheckoutMode)
            case ChoiceField.DEPTH:
                return (None, RECIPE_OPTION, *DEPTHS)
            case ChoiceField.REF | ChoiceField.PATH:
                return ()
            case _:  # pragma: no cover - mypy proves every field is matched
                assert_never(choice)

    def current(self, choice: ChoiceField) -> Option:
        """A picker's current option (``None``: the default)."""
        return self.mode if choice is ChoiceField.MODE else self.depth if choice is ChoiceField.DEPTH else None

    def text(self, choice: ChoiceField) -> str:
        """A text editor's value when nothing is typed in it."""
        return self.ref if choice is ChoiceField.REF else self.path if choice is ChoiceField.PATH else ""

    def pending(self, choice: ChoiceField, typed: str) -> bool:
        """A value typed and not applied yet (Enter, or the editor left, applies it)."""
        return typed.strip() != self.text(choice)


@dataclass(frozen=True, kw_only=True)
class ConfigurationsForm:
    """The configurations the selected steps' actions can run on (retry, the extras): each on or off for the session,
    never changing what a profile runs."""

    options: tuple[Configuration, ...]
    on: frozenset[Configuration]
    enabled: bool


@dataclass(frozen=True)
class VariantRow:
    """A variant of the recipe, by its short name: whether it runs on this host (``why``: ``None``, by default; else
    why not, or why only when chosen), whether the runs build it (``on``: for the session; the profile is not
    changed), its steps."""

    variant: Variant
    name: str
    why: HostVerdict
    on: bool
    keys: tuple[StepKey, ...]

    @property
    def runs_here(self) -> bool:
        """Whether it can be turned on: it runs on this host, by default or when chosen."""
        return not isinstance(self.why, Unrunnable)


@dataclass(frozen=True, kw_only=True)
class VariantsView:
    """Every variant of the recipe; ``enabled``: they can be turned on or off now (no run, no past run shown)."""

    rows: tuple[VariantRow, ...]
    enabled: bool


class ViewCode(StrEnum):
    BUSY = "view.busy"
    STEP_UNKNOWN = "view.step.unknown"
    NO_CONFIGURATION = "view.configuration.none"
    READ_ONLY = "view.read-only"
    RUN_UNKNOWN = "view.run.unknown"
    STEP_NOT_IN_RECIPE = "view.step.not-in-recipe"
    NOT_A_CHECKOUT = "view.not-a-checkout"
    NO_REPORT = "view.report.none"
    REPORT_NOT_WRITTEN = "view.report.not-written"
    PATH_RELATIVE = "view.path.relative"
    PATH_SHARED = "view.path.shared"
    OPTION_UNKNOWN = "view.option.unknown"
    NOT_OWN = "view.profile.not-own"
    MOVING = "view.workspace.moving"
    NOT_MOVABLE = "view.workspace.not-movable"
    KEPT = "view.workspace.kept"
    PLACE_MISSING = "view.place.missing"
    TOOL_MISSING = "view.place.tool-missing"
    CLEANING = "view.workspace.cleaning"


Launcher = Callable[[Sequence[str], Path, Mapping[str, str] | None], None]
"""Starts a program on its own (``foundation.process.start_detached``; the tests' own records it)."""

Shown = Diagnostic | RecordedDiagnostic
"""A diagnostic as shown: of this run, or read back from a past one (its code is then the recorded text)."""


class StepStatus(Enum):
    PENDING = "pending"  # selected, not started yet
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    SKIPPED = "skipped"
    REUSED = "reused"


class RunPhase(Enum):
    IDLE = "idle"  # no run yet
    RUNNING = "running"
    STOPPING = "stopping"  # asked to stop, not ended yet
    SUCCESS = "success"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    UNFINISHED = "not ended"  # a past run whose record has no end: still running elsewhere, or stopped by a crash

    @property
    def active(self) -> bool:
        return self in (RunPhase.RUNNING, RunPhase.STOPPING)


_FINISHED = {
    Status.SUCCESS: (StepStatus.SUCCESS, RunPhase.SUCCESS),
    Status.FAILED: (StepStatus.FAILED, RunPhase.FAILED),
    Status.INTERRUPTED: (StepStatus.INTERRUPTED, RunPhase.INTERRUPTED),
}


@dataclass(frozen=True, kw_only=True)
class LogLine:
    action: str
    text: str
    stream: Stream = Stream.STDOUT


@dataclass(frozen=True, kw_only=True)
class LastOutcome:
    """How the step ended the last time a run did something with it (a skipped step does nothing)."""

    outcome: StepOutcome
    run_id: str
    action: str | None


@dataclass(frozen=True, kw_only=True)
class CheckoutRow:
    """A checkout as the next run does it, and as it is on disk."""

    ref: str
    mode: CheckoutMode
    chosen: CheckoutMode | None  # the mode chosen for it here, over every other
    depth: int | None = None
    chosen_depth: int | None = None  # the depth chosen for it here (0: the full history)
    chosen_ref: str | None = None  # the ref chosen for it here
    chosen_path: Path | None = None  # one's own checkout chosen for it here
    chosen_workspace: bool = False  # the workspace's folder chosen for it here, over one's own checkout
    known_refs: tuple[str, ...] = ()  # the branches and tags its clone knows: what a ref field suggests
    local_path: Path | None
    on_disk: str
    view: CheckoutView | None = None  # its settings and where they come from, on disk, the next run
    defaults: CheckoutView | None = None  # the same without the choices made here: what "default" gives
    changed_on_disk: str | None = None  # how it changed since the last run (or since the window opened)


@dataclass(frozen=True, kw_only=True)
class StepRow:
    """A step as drawn: what the recipe says, what the plan decided, what the run did."""

    key: StepKey
    title: str
    tags: frozenset[str]
    extras: tuple[Action, ...]
    decision: Decision | None = None  # none: no profile previewed or run yet
    status: StepStatus | None = None  # none: not in a run yet
    action: str | None = None  # the running action, else the last one run
    duration_s: float | None = None  # the actions run, together
    diagnostics: tuple[Shown, ...] = ()
    skip_reason: SkipReason | None = None
    reused_by: StepKey | None = None
    log_dropped: int = 0  # the earliest lines no longer in memory (still in the run folder)
    last: LastOutcome | None = None
    checkout: CheckoutRow | None = None  # none: not a checkout
    configurations: tuple[Configuration, ...] = ()  # what its actions can run on (a build's)
    build: BuildState | None = None  # none: not a build; else its settings and its state on disk
    ran_with: tuple[RecordedSetting, ...] = ()  # the values the run shown used (Step.settings), and from where
    variant: str | None = None  # the short name of its variant (``application.variant_names``); none: common

    @property
    def label(self) -> str:
        """Its full name: the key of its outcomes in the history."""
        return self.key.describe()

    @property
    def name(self) -> str:
        """Its name as drawn: its variant by its short name."""
        return f"{self.key.id} [{self.variant}]" if self.variant is not None else self.label

    def action_named(self, name: str) -> Action | None:
        return next((a for a in self.extras if a.name == name), None)

    def fresh(self) -> "StepRow":
        """The row before any plan or run: what the recipe, the disk and the last run say."""
        return StepRow(
            key=self.key,
            title=self.title,
            tags=self.tags,
            extras=self.extras,
            last=self.last,
            checkout=self.checkout,
            configurations=self.configurations,
            build=self.build,
            variant=self.variant,
        )


@dataclass(frozen=True)
class TreeNode:
    """A step id and its steps: one (a leaf), or one per variant. ``title``: drawn as a group's title is (bold): a
    step id of several variants alone at the top of the tree, beside the groups (a variant's release manifest)."""

    step_id: str
    keys: tuple[StepKey, ...]
    title: bool = False


@dataclass(frozen=True)
class GroupNode:
    """Consecutive step ids of one group (at least two), in the order they run."""

    group: str
    nodes: tuple[TreeNode, ...]

    @property
    def keys(self) -> tuple[StepKey, ...]:
        return tuple(k for n in self.nodes for k in n.keys)


TreeItem = TreeNode | GroupNode


def make_tree(nodes: tuple[tuple[TreeNode, str | None], ...]) -> tuple[TreeItem, ...]:
    """Each node with its group: consecutive nodes of one group, more than one, under a ``GroupNode``."""
    runs: list[tuple[str | None, list[TreeNode]]] = []
    for node, group in nodes:
        if runs and group is not None and runs[-1][0] == group:
            runs[-1][1].append(node)
        else:
            runs.append((group, [node]))
    tree: list[TreeItem] = []
    for group, members in runs:
        if group is not None and len(members) > 1:
            tree.append(GroupNode(group, tuple(members)))
        else:
            tree.extend(dataclasses.replace(m, title=len(m.keys) > 1) for m in members)
    return tuple(tree)


@dataclass(frozen=True, kw_only=True)
class RunView:
    phase: RunPhase = RunPhase.IDLE
    run_id: str | None = None
    profile: str | None = None
    duration_s: float | None = None
    diagnostics: tuple[Shown, ...] = ()  # the plan's warnings, then the run's own at its end
    notices: tuple[Shown, ...] = ()  # the problems of the run itself, as they happen


@dataclass(frozen=True, kw_only=True)
class ViewState:
    """A snapshot: the UI draws it, nothing in it changes."""

    run: RunView
    tree: tuple[TreeItem, ...]
    graph: Graph  # the repositories in layers, each below the ones it depends on
    rows: Mapping[StepKey, StepRow]
    profiles: tuple[Available, ...]
    history: tuple[Diagnostic, ...]  # runs whose record cannot be read
    runs: tuple[RecordedRun, ...]  # the past runs, newest first
    viewing: str | None = None  # the past run shown instead of the live one: read only
    profile: str | None = None  # the profile previewed or run last
    unsaved: bool = False  # choices made here, in no profile yet (save_profile)
    planned: tuple[Diagnostic, ...] = ()  # the warnings of the plan previewed or run last
    own: bool = False  # the current profile is one of the developer's: it can be saved over, renamed, deleted
    selected: tuple[StepKey, ...] = ()  # what the details show and the step commands act on
    follow: bool = True  # the selection follows the running step, until the developer selects one
    only_running: bool = False  # the tree shows only the steps the plan runs
    hidden: frozenset[Variant] = frozenset()  # the variants not drawn: off, or not run on this host
    dependencies_only: bool = False  # the graph leaves out the repositories with no dependency either way

    def row(self, key: StepKey) -> StepRow:
        return self.rows[key]

    def in_view(self, key: StepKey) -> bool:
        """The step's variant is drawn (a common step: always); the counts of a group are of these steps."""
        return not key.scope.variants() & self.hidden

    def shown(self, key: StepKey) -> bool:
        """The tree shows the step: one in view, and (``only_running``) one the plan runs."""
        return self.in_view(key) and (not self.only_running or isinstance(self.rows[key].decision, Selected))

    @property
    def read_only(self) -> bool:
        return self.viewing is not None

    @property
    def reportable(self) -> bool:
        """The run shown has a report (``RunViewModel.report``): a past one, or the live one once it has ended."""
        return self.run.run_id is not None and not self.run.phase.active


@dataclass(frozen=True, kw_only=True)
class Changes:
    """What changed since the last ``take_changes``. ``everything``: redraw it all (a new plan, a new run, the end
    of a run); the logs were cleared then, ``lines`` holds what came after."""

    everything: bool = False
    run: bool = False
    steps: frozenset[StepKey] = frozenset()
    lines: Mapping[StepKey, tuple[LogLine, ...]] = field(default_factory=dict)
    started: tuple[StepKey, ...] = ()  # the steps that started, in order
    selection: bool = False  # the view-model moved the selection (following the run): the UI shows it

    @property
    def empty(self) -> bool:
        return not (self.everything or self.run or self.steps or self.lines or self.selection)


@dataclass(frozen=True)
class Started:
    run_id: str


@dataclass(frozen=True)
class Done:
    message: str


@dataclass(frozen=True)
class Refused:
    diagnostics: tuple[Diagnostic, ...]


@dataclass(frozen=True)
class Confirm:
    """A question for the user; ``go()`` on a yes, nothing on a no."""

    question: str
    go: Callable[[], "Request"]


@dataclass(frozen=True)
class Discard:
    """After a yes to a clean, the second and louder question: the checkouts it keeps for their work found nowhere
    else. ``go(ticked)``: the clean done, the checkouts ``ticked`` (paths of ``kept``) deleted too, their work lost;
    ``go(())``: all kept. No answer: nothing done."""

    workspace: Path
    kept: tuple[Kept, ...]
    go: Callable[[Collection[Path]], "Request"]


Request = Started | Done | Refused | Confirm | Discard
"""What a command did: a closed set, matched by the UI (``assert_never``)."""


class PlaceKind(Enum):
    PROJECT = "project"
    WORKSPACE = "workspace"
    SOURCES = "sources"
    BUILD = "build"
    INSTALL = "install"
    DEPLOY = "deploy"
    OUTPUT = "output"  # a folder another kind of step writes (its claims)


@dataclass(frozen=True)
class Place:
    """A folder the developer may want to open: what it is, where, whether it is there. ``configuration``: a build
    folder's (``None``: a multi-config build's, of every configuration); ``source``: the repository a build is of;
    ``variant``: a build's variant (full id); ``tools``: the tools that can open it on this host."""

    kind: PlaceKind
    path: Path
    there: bool
    tools: tuple[Tool, ...]
    configuration: Configuration | None = None
    source: Path | None = None
    variant: str | None = None


@dataclass(frozen=True)
class EditorStart:
    """What the profile editor opens with (``RunViewModel.editing``): the session, the recipe's steps in run order
    and their tree, the profile it starts from (``new``: never saved under its name)."""

    session: Session
    steps: tuple[Step, ...]
    tree: tuple[TreeItem, ...]
    profile: Profile
    new: bool


class _Pending:
    """The changes not taken yet."""

    def __init__(self) -> None:
        self.everything = False
        self.run = False
        self.steps: set[StepKey] = set()
        self.lines: dict[StepKey, deque[LogLine]] = {}
        self.started: list[StepKey] = []
        self.selection = False
        self.woken = False  # the UI was woken for these changes

    @property
    def empty(self) -> bool:
        return not (self.everything or self.run or self.steps or self.lines or self.selection)

    def take(self) -> Changes:
        changes = Changes(
            everything=self.everything,
            run=self.run,
            steps=frozenset(self.steps),
            lines={key: tuple(lines) for key, lines in self.lines.items()},
            started=tuple(self.started),
            selection=self.selection,
        )
        self.everything, self.run, self.woken, self.selection = False, False, False, False
        self.steps, self.lines, self.started = set(), {}, []
        return changes


class RunViewModel:
    def __init__(self, session: Session, *, wake: Wake | None = None, launch: Launcher = start_detached) -> None:
        self._session = session
        self._wake = wake
        self._start_program = launch
        self._lock = threading.RLock()
        steps = run_order(session.recipe.steps).value or session.recipe.steps  # as they run (a cycle: the plan says it)
        short = short_variant_names(v.name for s in steps for v in s.scope.variants())
        self._short_names = short
        by_variant: dict[Variant, list[StepKey]] = {}
        for step in steps:
            for variant in step.scope.variants():
                by_variant.setdefault(variant, []).append(step.key)
        self._variant_keys = {v: tuple(keys) for v, keys in by_variant.items()}  # each variant: its steps, as they run
        self._rows: dict[StepKey, StepRow] = {
            s.key: StepRow(
                key=s.key,
                title=s.title,
                tags=s.tags,
                extras=s.extras,
                configurations=s.configurations(),
                variant=next((short[v.name] for v in s.scope.variants()), None),
            )
            for s in steps
        }
        ids: dict[str, list[StepKey]] = {}
        groups: dict[str, str | None] = {}
        for step in steps:
            ids.setdefault(step.id, []).append(step.key)
            groups.setdefault(step.id, step.group)
        self._steps_by_key = {s.key: s for s in steps}
        self._graphs = {only: dependency_graph(steps, dependencies_only=only) for only in (False, True)}
        self._dependencies_only = False
        self._tree = make_tree(tuple((TreeNode(i, tuple(keys)), groups[i]) for i, keys in ids.items()))
        self._logs: dict[StepKey, deque[LogLine]] = {key: deque(maxlen=LOG_LINES) for key in self._rows}
        self._run = RunView()
        self._planned: tuple[Diagnostic, ...] = ()
        self._history: tuple[Diagnostic, ...] = ()
        self._pending = _Pending()
        self._running: RunningExecution[Any] | None = None
        self._stop_asked = False
        self._runs: tuple[RecordedRun, ...] = ()
        self._viewed: _Viewed | None = None
        self._chosen: dict[str, CheckoutChoice] = {}  # per checkout id: a mode, a depth
        self._dropped: set[str] = set()  # checkouts taken out of the profile being edited (Defaults), until saved
        self._on_disk: dict[StepKey, CheckoutState] = {}  # the checkouts as last read from disk
        self._off: set[Configuration] = set()  # the configurations the step commands skip (the session's)
        self._verdicts = session.verdicts()  # each variant: None when it runs on this host by default, else why not
        self._off_by_default = frozenset(v for v, why in self._verdicts.items() if isinstance(why, OffByDefault))
        self._variants_off: set[Variant] = set(self._off_by_default)  # variants that run here, off (the session's)
        self._profile: Profile | None = None  # the profile previewed or run: its checkout modes
        self._baseline: dict[StepKey, str] = {}  # each checkout as it was at the last run (described)
        self._baseline_when = ""
        self._refreshing = False
        self._deleting: set[Path] = set()  # places moved aside by a clean, being deleted on a thread
        self._moving = False  # the workspace being moved, on a thread: every command refused
        first = next(iter(self._rows), None)
        self._selected: tuple[StepKey, ...] = (first,) if first is not None else ()  # the first step, from the start
        self._follow = True
        self._only_running = False
        self._load_last()
        self._refresh_checkouts(disk=True, baseline="the window opened")
        self._pending = _Pending()  # the first state is drawn whole: nothing changed yet

    # --- what the UI draws ---

    def state(self) -> ViewState:
        with self._lock:
            viewed = self._viewed
            own = viewed is None and self._session.own((self._profile or ALL).name)
            return ViewState(
                run=viewed.run if viewed is not None else self._run,
                tree=self._tree,
                graph=self._graphs[self._dependencies_only],
                rows=dict(viewed.rows if viewed is not None else self._rows),
                profiles=self._session.available,
                history=self._history,
                runs=self._runs,
                viewing=viewed.record.run_id if viewed is not None else None,
                profile=self._profile.name if self._profile is not None else None,
                unsaved=self._unsaved(),
                planned=self._planned if viewed is None else (),
                own=own,
                selected=self._selected,
                follow=self._follow,
                only_running=self._only_running,
                hidden=self._hidden(),
                dependencies_only=self._dependencies_only,
            )

    def log(self, key: StepKey) -> tuple[LogLine, ...]:
        """The lines of a step kept in memory (``StepRow.log_dropped``: the ones before them); of a past run, the last
        lines of its log files."""
        with self._lock:
            viewed = self._viewed
            if viewed is None:
                return tuple(self._logs[key])
        return _read_logs(viewed.entries.get(key, ()))

    def take_changes(self) -> Changes:
        """What changed since the last call; the next change wakes the UI again. While a past run is shown, the live
        steps and lines are not given (the whole state is redrawn when the live run is shown again)."""
        with self._lock:
            changes = self._pending.take()
            if self._viewed is not None:
                return Changes(everything=changes.everything, run=changes.run)
            return changes

    # --- commands ---

    def preview(self, profile_name: str) -> Request:
        """Show what a profile would do with each step (``StepRow.decision``), without running it."""
        with self._lock:
            if self._viewed is not None:
                return self._read_only()
            if self._run.phase.active:
                return self._busy()
            saved, planned = self._plan(profile_name)
            if saved is None or planned.value is None:
                return Refused(planned.diagnostics)
            self._profile = saved
            self._planned = planned.diagnostics
            self._apply_plan(planned.value, status=False)
        self._refresh_checkouts(disk=False)
        self._notify()
        return Done(f"profile {profile_name}: {len(planned.value.selected)} step(s) would run")

    def select(self, *keys: StepKey) -> None:
        """The developer selects steps (a step, the variants of a step id, a group): the selection stays there,
        the run is no longer followed. The UI draws it at once: no change is told for it."""
        with self._lock:
            known = tuple(k for k in keys if k in self._rows)
            if known and known != self._selected:
                self._selected, self._follow = known, False

    def set_follow(self, on: bool) -> None:
        """Follow the run (the selection on the step that started last; at once on the one running), or not."""
        with self._lock:
            self._follow = on
            running = next((k for k, r in self._rows.items() if r.status is StepStatus.RUNNING), None)
            if on and running is not None and self._viewed is None:
                self._move_selection(running)
        self._notify()

    def set_only_running(self, on: bool) -> None:
        """The tree shows only the steps the plan runs, or every step."""
        with self._lock:
            if on != self._only_running:
                self._only_running = on
                self._pending.everything = True
                self._keep_selection_shown()
        self._notify()

    def set_dependencies_only(self, on: bool) -> None:
        """The graph without the repositories that depend on none and that none depends on, or with them."""
        with self._lock:
            if on != self._dependencies_only:
                self._dependencies_only = on
                self._pending.everything = True
        self._notify()

    def _hidden(self) -> frozenset[Variant]:
        """The variants the tree does not draw: those this host cannot run, those turned off. Under the lock."""
        return frozenset(v for v, why in self._verdicts.items() if isinstance(why, Unrunnable)) | self._variants_off

    def _shown(self, key: StepKey, hidden: frozenset[Variant]) -> bool:
        """As ``ViewState.shown``, on the live rows. Under the lock."""
        if key.scope.variants() & hidden:
            return False
        return not self._only_running or isinstance(self._rows[key].decision, Selected)

    def _keep_selection_shown(self) -> None:
        """A selection of hidden steps (only what runs, a variant turned off) moves to the first step shown, told to
        the UI. Under the lock."""
        hidden = self._hidden()
        if any(self._shown(k, hidden) for k in self._selected if k in self._rows):
            return
        first = next((k for k in self._rows if self._shown(k, hidden)), None)
        if first is not None:
            self._selected = (first,)
            self._pending.selection = True

    def _move_selection(self, key: StepKey) -> None:
        """Following the run (under the lock): the selection on ``key``, told to the UI."""
        if self._selected != (key,):
            self._selected = (key,)
            self._pending.selection = True

    def run(self, profile_name: str) -> Request:
        """Run a profile; the run is followed again."""
        refused = self._refused()
        if refused is not None:
            return refused
        with self._lock:
            self._follow = True
            self._pending.run = True  # the Follow button drawn again
        saved, planned = self._plan(profile_name)
        if saved is not None and planned.value is not None:
            with self._lock:
                self._profile = saved
        return self._launch(planned)

    def _plan(self, profile_name: str) -> tuple[Profile | None, Result[Plan]]:
        """The profile as saved, and the plan of it as edited here (the checkouts taken out of it, the choices made
        here). Another profile than the current one: nothing is taken out of it."""
        found = find_profile(self._session.available, profile_name)
        if found.value is None:
            return None, Result.failure(found.diagnostics)
        with self._lock:
            if self._profile is None or self._profile.name != profile_name:
                self._dropped.clear()
            edited = _without(found.value, self._dropped)
        return found.value, self._session.plan_for(edited, None, self._choices(), self._chosen_variants())

    def _chosen_variants(self) -> frozenset[Variant] | None:
        """The variants the runs build: ``None`` when those of this host's default are (every one that runs here but
        those off by default)."""
        with self._lock:
            if self._variants_off == self._off_by_default:
                return None
            runs = (v for v, why in self._verdicts.items() if not isinstance(why, Unrunnable))
            return frozenset(v for v in runs if v not in self._variants_off)

    def _edited(self) -> Profile | None:
        """The current profile as edited here: the checkouts taken out of it (Defaults) gone. Under the lock."""
        if self._profile is None:
            return None
        return _without(self._profile, self._dropped)

    def _unsaved(self) -> bool:
        """Choices made here that a Save would keep (the workspace's folder alone is the session's), or a checkout
        taken out of a profile that names it. Under the lock."""
        named = {i for i, _ in self._profile.checkouts} if self._profile is not None else set()
        kept = any(dataclasses.replace(c, recipe_folder=False) != CheckoutChoice() for c in self._chosen.values())
        return kept or bool(self._dropped & named)

    def retry(self, *keys: StepKey) -> Request:
        """Run steps again (a step, or every variant of a step id), their default action alone, on the configurations
        that are on."""
        return self._step_command("retry", keys, DEFAULT)

    def extra(self, action: str, *keys: StepKey) -> Request:
        """Run one action of steps (an extra, or the default one by its name), on the configurations that are on."""
        return self._step_command("extra", keys, NamedActions((action,)))

    def _step_command(self, name: str, keys: tuple[StepKey, ...], actions: ActionChoice) -> Request:
        selections = self._key_selections(keys, actions)
        if isinstance(selections, Refused):
            return selections
        return self._steps(keys, self._with_modes(Profile(name=name, selections=selections)))

    def _key_selections(self, keys: Collection[StepKey], actions: ActionChoice) -> tuple[Selection, ...] | Refused:
        """A selection per step, on the configurations that are on (none on: refused)."""
        selections: list[Selection] = []
        with self._lock:
            for key in keys:
                row = self._rows.get(key)
                has = row.configurations if row is not None else ()
                on = frozenset(c for c in has if c not in self._off)
                if has and not on:
                    names = ", ".join(c.name for c in has)
                    diagnostic = Diagnostic.error(
                        ViewCode.NO_CONFIGURATION, f"{key.describe()}: none of its configurations is on ({names})"
                    )
                    return Refused((diagnostic,))
                chosen = OnlyConfigurations(on) if len(on) < len(has) else EVERY_CONFIGURATION
                selections.append(Selection(target=KeyTarget(key), actions=actions, configurations=chosen))
        return tuple(selections)

    def configurations_form(self, *keys: StepKey) -> ConfigurationsForm | None:
        """The configurations of the selected steps (none: no step has any), in the order of the steps."""
        with self._lock:
            found = [c for k in keys if k in self._rows for c in self._rows[k].configurations]
            options = tuple(dict.fromkeys(found))
            on = frozenset(c for c in options if c not in self._off)
        if not options:
            return None
        return ConfigurationsForm(options=options, on=on, enabled=not self.running and self._viewed is None)

    def set_configuration(self, configuration: Configuration, on: bool) -> None:
        """Whether the step commands run on ``configuration`` (for the session)."""
        with self._lock:
            if on:
                self._off.discard(configuration)
            else:
                self._off.add(configuration)

    def variants_view(self) -> VariantsView | None:
        """The variants of the recipe on this host (none: no variant is a build's, as a recipe without variants)."""
        if not any(v.platform is not None for v in self._verdicts):
            return None
        with self._lock:
            rows = tuple(
                VariantRow(
                    variant=v,
                    name=self._short_names[v.name],
                    why=why,
                    on=not isinstance(why, Unrunnable) and v not in self._variants_off,
                    keys=self._variant_keys.get(v, ()),
                )
                for v, why in self._verdicts.items()
            )
            enabled = not self._run.phase.active and self._viewed is None and not self._moving
        return VariantsView(rows=rows, enabled=enabled)

    def set_variant(self, variant: Variant, on: bool) -> Request | None:
        """Whether the runs build ``variant`` (for the session); the profile previewed is shown again with it."""
        refused = self._refused()
        if refused is not None:
            return refused
        with self._lock:
            if on:
                self._variants_off.discard(variant)
            else:
                self._variants_off.add(variant)
            profile = self._profile
            self._pending.everything = True  # its steps drawn, or no longer
            self._keep_selection_shown()
        if profile is not None:
            return self.preview(profile.name)
        self._notify()
        return None

    def set_checkout_mode(self, mode: CheckoutMode | None, *keys: StepKey) -> Request:
        """The mode of these checkouts in the next runs, over every other choice (``None``: no choice here)."""
        said = mode.value if mode is not None else "no mode chosen here"
        return self._choose(keys, lambda c, _: dataclasses.replace(c, mode=mode), said)

    def set_checkout_depth(self, depth: int | None, *keys: StepKey) -> Request:
        """The depth of these checkouts in the next runs, over every other choice (``0``: the full history; ``None``:
        no choice here)."""
        said = depth_text(depth) if depth is not None else "no depth chosen here"
        return self._choose(keys, lambda c, _: dataclasses.replace(c, depth=depth), said)

    def set_checkout_ref(self, ref: str | None, *keys: StepKey) -> Request:
        """Another branch, tag or commit for these checkouts (``None`` or empty: the recipe's)."""
        ref = ref.strip() if ref is not None and ref.strip() else None
        return self._choose(keys, lambda c, _: dataclasses.replace(c, ref=ref), f"ref {ref or 'as set'}")

    def set_checkout_path(self, path: Path | None, *keys: StepKey) -> Request:
        """One's own checkout for these checkouts, used as it is (mode keep); ``None``: the workspace's."""
        if path is not None and not path.is_absolute():
            return Refused((Diagnostic.error(ViewCode.PATH_RELATIVE, f"{path}: give the absolute path of a folder"),))
        if path is not None and len({k.id for k in keys}) > 1:
            return Refused((Diagnostic.error(ViewCode.PATH_SHARED, "one folder is one checkout: select one"),))
        said = f"your own checkout {path}" if path is not None else "the workspace's checkout"
        return self._choose(keys, lambda c, _: dataclasses.replace(c, local_path=path, recipe_folder=False), said)

    def set_to_recipe(self, fields: Collection[ChoiceField], *keys: StepKey) -> Request:
        """The recipe's values of these checkouts, over every other choice (a profile's, the developer's file)."""

        def recipe(choice: CheckoutChoice, step: Checkout) -> CheckoutChoice:
            for wanted in fields:
                match wanted:
                    case ChoiceField.REF:
                        choice = dataclasses.replace(choice, ref=step.ref)
                    case ChoiceField.DEPTH:
                        choice = dataclasses.replace(choice, depth=step.depth or 0)
                    case ChoiceField.MODE:
                        choice = dataclasses.replace(choice, mode=step.mode)
                    case ChoiceField.PATH:
                        own = step.local_path
                        choice = dataclasses.replace(choice, local_path=own, recipe_folder=own is None)
                    case _:  # pragma: no cover - mypy proves every field is matched
                        assert_never(wanted)
            return choice

        said = ", ".join(f.value for f in ChoiceField if f in fields)
        return self._choose(keys, recipe, f"the recipe's {said}")

    def choices_form(self, *keys: StepKey) -> ChoicesForm | None:
        """The choices of these steps; ``None`` unless they are all checkouts of the live run (a past run shown: its
        details only)."""
        state = self.state()
        rows = [state.rows.get(k) for k in keys]
        checkouts = [r.checkout for r in rows if r is not None and r.checkout is not None]
        if not keys or len(checkouts) != len(keys) or state.read_only:
            return None
        one = len({k.id for k in keys}) == 1
        modes = {c.chosen for c in checkouts}
        depths = {c.chosen_depth for c in checkouts}
        refs = {c.chosen_ref for c in checkouts}
        path = checkouts[0].chosen_path if len(checkouts) == 1 else None
        return ChoicesForm(
            keys=keys,
            place=FormPlace.ROWS if len(keys) == 1 else FormPlace.GROUP,
            fields=(ChoiceField.REF, ChoiceField.DEPTH, ChoiceField.MODE, *((ChoiceField.PATH,) if one else ())),
            enabled=not self.running,
            mode=modes.pop() if len(modes) == 1 else None,
            depth=depths.pop() if len(depths) == 1 else None,
            ref=(refs.pop() or "") if len(refs) == 1 else "",
            path=str(path) if path is not None else "",
            workspace=all(c.chosen_workspace for c in checkouts),
            refs=tuple(sorted({ref for c in checkouts for ref in c.known_refs})),
        )

    def pick_choice(self, choice: ChoiceField, option: Option, *keys: StepKey) -> Request | None:
        """An option of a picker (mode, depth) for these checkouts; ``None``: it is the current one, nothing to do."""
        form = self.choices_form(*keys)
        if form is not None and option is not RECIPE_OPTION and option == form.current(choice):
            return None
        if option is RECIPE_OPTION:
            return self.set_to_recipe({choice}, *keys)
        match choice:
            case ChoiceField.MODE if option is None or isinstance(option, CheckoutMode):
                return self.set_checkout_mode(option, *keys)
            case ChoiceField.DEPTH if option is None or (isinstance(option, int) and option >= 0):
                return self.set_checkout_depth(option, *keys)
        return Refused((Diagnostic.error(ViewCode.OPTION_UNKNOWN, f"{choice.value}: no option {option!r}"),))

    def type_choice(self, choice: ChoiceField, typed: str, *keys: StepKey) -> Request | None:
        """A value typed in a text editor (ref, path), applied when Enter is pressed or the editor left; ``None``: it
        is the current one, nothing to do."""
        form = self.choices_form(*keys)
        if form is not None and not form.pending(choice, typed):
            return None
        text = typed.strip()
        match choice:
            case ChoiceField.REF:
                return self.set_checkout_ref(text, *keys)
            case ChoiceField.PATH:
                return self.set_checkout_path(Path(text).expanduser() if text else None, *keys)
        return Refused((Diagnostic.error(ViewCode.OPTION_UNKNOWN, f"{choice.value}: chosen from a list, not typed"),))

    def checkout_keys(self) -> tuple[StepKey, ...]:
        """Every checkout of the recipe: what the plan-wide resets apply to."""
        with self._lock:
            return tuple(k for k, r in self._rows.items() if r.checkout is not None)

    def reset_choices(self, reset: Reset, *keys: StepKey) -> Request:
        match reset:
            case Reset.UNDO:
                return self.undo_choices(*keys)
            case Reset.DEFAULTS:
                return self.set_defaults(*keys)
            case _:  # pragma: no cover - mypy proves every reset is matched
                assert_never(reset)

    def set_checkout_workspace(self, on: bool, *keys: StepKey) -> Request:
        """The workspace's folder for these checkouts, over one's own checkout (``[repos.<id>]``'s path); for this
        session only: the developer's file is over every profile, so no profile can say it."""
        said = "the workspace's folder" if on else "no folder chosen here"
        return self._choose(keys, lambda c, _: dataclasses.replace(c, local_path=None, recipe_folder=on), said)

    def undo_choices(self, *keys: StepKey) -> Request:
        """Take back every choice made here for these checkouts: as the profile and the developer's file say (a
        checkout taken out of the profile by Defaults is in it again)."""
        with self._lock:
            self._dropped -= {k.id for k in keys}
        return self._choose(keys, lambda _, __: CheckoutChoice(), "no choice here")

    def set_defaults(self, *keys: StepKey) -> Request:
        """These checkouts no longer edited: the choices made here taken back and their entries taken out of the
        profile being edited (a Save writes it without them): the recipe, then the developer's file."""
        with self._lock:
            known = all(k in self._rows and self._rows[k].checkout is not None for k in keys)
            if known and keys and self._viewed is None:
                self._dropped |= {k.id for k in keys}
        return self._choose(keys, lambda _, __: CheckoutChoice(), "the defaults")

    def refresh_checkouts(self, *, background: bool = False) -> None:
        """Read the checkouts on disk again (the window got the focus: the developer may have changed them); not
        during a run (it changes them), nor while a past run is shown, nor twice at once. ``background``: on a
        thread of its own (git takes time; the UI is woken when it is done)."""
        with self._lock:
            if self._run.phase.active or self._viewed is not None or self._refreshing or self._moving:
                return
            self._refreshing = True

        def read() -> None:
            try:
                self._refresh_checkouts(disk=True)
            except Exception as e:  # the guard of a UI command (B19)
                diagnostic = self._report("the view-model, reading the checkouts", e)
                with self._lock:
                    self._run = dataclasses.replace(self._run, notices=(*self._run.notices, diagnostic))
                    self._pending.run = True
            finally:
                with self._lock:
                    self._refreshing = False
            self._notify()

        if background:
            threading.Thread(target=read, name="csorchestrator-checkouts", daemon=True).start()
        else:
            read()

    def save_profile(self, name: str) -> Request:
        """Save as: the current profile (``all`` before any) with the choices made here, a new profile ``name`` in the
        developer's file; it is the current profile then, the choices its own. It stands alone: nothing in it names
        the profile it came from."""
        refused = self._refused()
        if refused is not None:
            return refused
        profile = dataclasses.replace(self._with_choices(), name=name)
        return self._saved(self._session.save_profile(profile, saved_on()), current=name)

    def overwrite_profile(self) -> Request:
        """Save: the current profile, one of the developer's, overwritten with the choices made here."""
        refused = self._refused() or self._not_own()
        if refused is not None:
            return refused
        profile = self._with_choices()
        return self._saved(self._session.edit_profile(profile.name, profile, saved_on()), current=profile.name)

    def duplicate_profile(self, name: str) -> Request:
        """A copy of the current profile as it is saved (not the choices made here), named ``name``; the current
        profile stays."""
        refused = self._refused()
        if refused is not None:
            return refused
        with self._lock:
            base = self._profile or ALL
        saved = self._session.save_profile(dataclasses.replace(base, name=name), saved_on())
        if saved.value is None:
            return Refused(saved.diagnostics)
        with self._lock:
            self._session = saved.value
            self._pending.everything = True
        self._notify()
        return Done(f"profile {base.name} copied as {name}")

    def rename_profile(self, name: str) -> Request:
        """The current profile, one of the developer's, named ``name``; the choices made here stay, unsaved."""
        refused = self._refused() or self._not_own()
        if refused is not None:
            return refused
        with self._lock:
            base = self._profile or ALL
        renamed = dataclasses.replace(base, name=name)
        edited = self._session.edit_profile(base.name, renamed, saved_on())
        if edited.value is None:
            return Refused(edited.diagnostics)
        with self._lock:
            self._session = edited.value
            self._profile = renamed  # the same profile: what was taken out of it stays out
            self._pending.everything = True
        return self.preview(name)

    def delete_profile(self) -> Request:
        """The current profile, one of the developer's, deleted from their file (asked first); then ``all``, the
        choices made here dropped."""
        refused = self._refused() or self._not_own()
        if refused is not None:
            return refused
        with self._lock:
            name = (self._profile or ALL).name

        def go() -> Request:
            deleted = self._session.edit_profile(name, None, "")
            if deleted.value is None:
                return Refused(deleted.diagnostics)
            return self._saved(deleted, current=ALL.name)

        return Confirm(f"delete profile {name} from {LOCAL_FILE}? It cannot be undone.", go)

    def editing(self, *, new: bool) -> EditorStart | Refused:
        """What the profile editor starts from: the current profile as saved (``all`` before any), one's own; or,
        ``new``, a copy of it (any profile), unnamed until saved."""
        refused = self._refused() or (None if new else self._not_own())
        if refused is not None:
            return refused
        with self._lock:
            base = self._profile or ALL
        if new:
            base = dataclasses.replace(base, name="", description="")
        return EditorStart(self._session, tuple(self._steps_by_key.values()), self._tree, base, new=new)

    def profile_saved(self, session: Session, name: str) -> Request:
        """The editor saved profile ``name`` (``session``: with it): it is the current profile, previewed; the
        checkout choices made here stay, not saved."""
        with self._lock:
            self._session = session
            self._pending.everything = True
        return self.preview(name)

    def discard_choices(self) -> Request:
        """The choices made here dropped: the current profile as it is saved."""
        with self._lock:
            self._chosen.clear()
            self._dropped.clear()
            name = self._profile.name if self._profile is not None else None
        if name is not None:
            self.preview(name)  # the steps the profile runs as saved
        self._refresh_checkouts(disk=False)
        self._notify()
        return Done("the choices made here dropped")

    def _with_choices(self) -> Profile:
        """The current profile as edited here, with the choices made here over its own (the workspace's folder: no
        path saved; the developer's file is over every profile)."""
        with self._lock:
            base = self._edited() or ALL
            chosen = dict(self._chosen)
        own = dict(base.checkouts)
        merged = {
            i: chosen.get(i, CheckoutChoice()).over(own.get(i, CheckoutChoice())) for i in own.keys() | chosen.keys()
        }
        checkouts = tuple(
            (i, dataclasses.replace(c, recipe_folder=False))
            for i, c in sorted(merged.items())
            if c != CheckoutChoice(recipe_folder=True)
        )
        return dataclasses.replace(base, checkouts=checkouts)

    def _saved(self, saved: Result[Session], *, current: str) -> Request:
        if saved.value is None:
            return Refused(saved.diagnostics)
        with self._lock:
            self._session = saved.value
            # saved: the choices are in the profile now; the workspace's folder stays, the session's only
            self._chosen = {i: CheckoutChoice(recipe_folder=True) for i, c in self._chosen.items() if c.recipe_folder}
            self._dropped.clear()
            self._pending.everything = True
        return self.preview(current)

    def _not_own(self) -> Refused | None:
        with self._lock:
            name = (self._profile or ALL).name
        if self._session.own(name):
            return None
        return Refused(
            (
                Diagnostic.error(
                    ViewCode.NOT_OWN,
                    f"profile {name} is not in {LOCAL_FILE}: it cannot be changed here",
                    hint="Save as… or Duplicate… makes one of yours",
                ),
            )
        )

    def _choose(
        self, keys: tuple[StepKey, ...], change: Callable[[CheckoutChoice, Checkout], CheckoutChoice], said: str
    ) -> Request:
        with self._lock:
            if self._viewed is not None:
                return self._read_only()
            rows = [self._rows.get(k) for k in keys]
            if not keys or any(r is None or r.checkout is None for r in rows):
                what = ", ".join(
                    k.describe() for k, r in zip(keys, rows, strict=True) if r is None or r.checkout is None
                )
                return Refused((Diagnostic.error(ViewCode.NOT_A_CHECKOUT, f"not a checkout: {what or 'nothing'}"),))
            recipe = {s.id: s for s in self._session.recipe.steps if isinstance(s, Checkout)}
            for key in keys:
                choice = change(self._chosen.get(key.id, CheckoutChoice()), recipe[key.id])
                if choice == CheckoutChoice():
                    self._chosen.pop(key.id, None)
                else:
                    self._chosen[key.id] = choice
        self._refresh_checkouts(disk=False)
        self._notify()
        names = ", ".join(sorted({k.id for k in keys}))
        return Done(f"{names}: {said}")

    def view(self, run_id: str | None) -> Request:
        """Show a past run (read only), or the live one again (``None``)."""
        if run_id is None:
            with self._lock:
                self._viewed = None
                self._pending.everything = True
            self._notify()
            return Done("the live run")
        found = self._session.history.find(run_id)
        if found.value is None:
            return Refused(found.diagnostics)
        viewed = _Viewed.of(found.value, self._rows)
        with self._lock:
            self._viewed = viewed
            self._pending.everything = True
        self._notify()
        return Done(f"run {found.value.run_id}, read only")

    def report(self) -> Result[str]:
        """The run shown as Markdown (``application.report``)."""
        state = self.state()
        if not state.reportable:
            return Result.failure([Diagnostic.error(ViewCode.NO_REPORT, "no finished run is shown")])
        found = self._session.history.find(state.run.run_id)
        if found.value is None:
            return Result.failure(found.diagnostics)
        return Result.success(markdown(found.value))

    def save_report(self, path: Path) -> Request:
        """Write the report of the run shown to ``path``."""
        made = self.report()
        if made.value is None:
            return Refused(made.diagnostics)
        try:
            write_text_atomic(path, made.value)
        except OSError as e:
            said = f"the report {path} is not written: {e.strerror or e}"
            return Refused((Diagnostic.error(ViewCode.REPORT_NOT_WRITTEN, said),))
        return Done(f"wrote {path}")

    def stop(self) -> None:
        """Stop the run: its commands are killed, the remaining steps skipped. Nothing to do without a run."""
        with self._lock:
            if not self._run.phase.active:
                return
            self._run = dataclasses.replace(self._run, phase=RunPhase.STOPPING)
            self._pending.run = True
            self._stop_asked = True
            running = self._running
        if running is not None:  # else the run is starting: stopped as soon as it has started
            running.stop()
        self._notify()

    def clean_history(self) -> Request:
        """Delete every run of the workspace (asked first)."""
        refused = self._refused()
        if refused is not None:
            return refused
        root = self._session.history.root
        return Confirm(f"delete every run in {root}?", self._clean)

    def clean_workspace(self, area: Area) -> Request:
        """Delete an area of the workspace (the run history kept): the plan in the question, done on a yes. The
        checkouts with work found nowhere else are kept (the command line deletes them, by name)."""
        refused = self._refused()
        if refused is not None:
            return refused
        with self._lock:
            busy = tuple(self._deleting)
        planned = plan_clean(self._session.workspace, area, busy=busy)
        if planned.value is None:
            return Refused(planned.diagnostics)
        plan = planned.value
        if not plan.doomed:  # nothing but checkouts with local work: only the question about them
            return self._kept_question(plan) if plan.kept else Done("\n".join(plan.lines()))
        return Confirm("\n".join([*plan.lines(), "delete them?"]), lambda: self._kept_question(plan))

    def _kept_question(self, plan: CleanPlan) -> Request:
        """Yes to the clean: when it keeps checkouts with local work, which to delete too."""
        if not plan.kept:
            return self._clean_workspace(plan)

        def go(ticked: Collection[Path]) -> Request:
            if not ticked:
                return self._clean_workspace(plan)
            with self._lock:
                busy = tuple(self._deleting)
            again = plan_clean(self._session.workspace, plan.area, discard=ticked, busy=busy)  # the latest state
            return Refused(again.diagnostics) if again.value is None else self._clean_workspace(again.value)

        return Discard(plan.workspace, plan.kept, go)

    def _clean_workspace(self, plan: CleanPlan) -> Request:
        refused = self._refused()
        if refused is not None:
            return refused
        moved = move_aside_plan(plan)  # instant: the workspace can be used again at once
        with self._lock:
            self._deleting.update(moved.asides)
        if moved.asides:
            threading.Thread(
                target=self._delete_aside, args=(moved.asides,), name="csorchestrator-clean", daemon=True
            ).start()
        self._refresh_checkouts(disk=True, baseline="the clean")
        self._notify()
        if moved.failed:
            return Refused(moved.problems)
        kept = f", {len(plan.kept)} checkout(s) kept" if plan.kept else ""
        return Done(f"{len(moved.asides)} deleted in {plan.area.describe()}{kept}")

    def _delete_aside(self, asides: tuple[Path, ...]) -> None:
        """On a thread: the places a clean moved aside deleted; a failure is a notice."""
        try:
            problems = delete_aside(self._session.workspace, asides).diagnostics
        except Exception as e:  # the guard of a UI command (B19)
            problems = (self._report("the view-model, deleting a cleaned area", e),)
        with self._lock:
            self._deleting.difference_update(asides)
            if problems:
                self._run = dataclasses.replace(self._run, notices=(*self._run.notices, *problems))
                self._pending.run = True
        self._notify()

    def workspace_place(self) -> WorkspacePlace | None:
        """Where the workspace is: its path (``<project>/_csw``) and the folder its content is in; ``None``: a
        workspace given apart from the project (``--workspace``), its place its own."""
        if self._session.workspace != self._session.project / STANDALONE_WORKSPACE:
            return None
        return place_of(self._session.project)

    def move_workspace(self, target: Path | None) -> Request:
        """The workspace to the folder ``target`` (``None``: back in the project folder), starting empty there: what it
        holds deleted (the run history too), the developer's file saying the new place. The plan in the question;
        the checkouts with work found nowhere else asked about after it (all of them deleted, or nothing moved). Done
        on a thread, every command refused meanwhile. The workspace's path does not change: the session goes on."""
        refused = self._refused()
        if refused is not None:
            return refused
        if self.workspace_place() is None:
            return Refused(
                (
                    Diagnostic.error(
                        ViewCode.NOT_MOVABLE,
                        f"the workspace {self._session.workspace} was given apart from the project: its place is its"
                        " own",
                        hint=f"open the project without a workspace: its {STANDALONE_WORKSPACE} can be moved",
                    ),
                )
            )
        if self.deleting:
            return Refused(
                (Diagnostic.error(ViewCode.CLEANING, "a clean is still deleting in the workspace", hint="wait"),)
            )
        planned = plan_move(self._session.project, target)
        if planned.value is None:
            return Refused(planned.diagnostics)
        plan = planned.value
        return Confirm("\n".join([*plan.lines(), "move it?"]), lambda: self._move_kept(plan))

    def _move_kept(self, plan: MovePlan) -> Request:
        """Yes to the move: the checkouts it would leave behind, deleted too or nothing moved."""
        if plan.clean is None or not plan.clean.kept:
            return self._move(plan)
        kept = plan.clean.kept

        def go(ticked: Collection[Path]) -> Request:
            if set(ticked) != {k.path for k in kept}:
                return Refused(
                    (
                        Diagnostic.error(
                            ViewCode.KEPT,
                            "nothing moved: the checkouts kept would stay behind",
                            hint="push their work, or tick them all",
                        ),
                    )
                )
            again = plan_move(self._session.project, None if plan.home else plan.target, discard=ticked)
            return Refused(again.diagnostics) if again.value is None else self._move(again.value)

        return Discard(plan.clean.workspace, kept, go)

    def _move(self, plan: MovePlan) -> Request:
        with self._lock:
            refused = self._refused()  # asked again: a confirmation may be answered after another command
            if refused is not None:
                return refused
            self._moving = True
            self._pending.run = True
        threading.Thread(target=self._apply_move, args=(plan,), name="csorchestrator-move", daemon=True).start()
        self._notify()
        return Done(f"moving the workspace to {plan.target}…")

    def _apply_move(self, plan: MovePlan) -> None:
        """On a thread: the move done; its outcome a notice."""
        try:
            said = apply_move(plan).diagnostics
        except Exception as e:  # the guard of a UI command (B19)
            said = (self._report("the view-model, moving the workspace", e),)
        with self._lock:
            self._moving = False
            self._load_last()  # the run history: gone with the rest
            self._run = dataclasses.replace(self._run, notices=(*self._run.notices, *said))
            self._pending.everything = True
        self._refresh_checkouts(disk=True)
        self._notify()

    # --- the places, opened in the developer's tools ---

    def project_places(self) -> tuple[Place, ...]:
        """The project folder and the workspace."""
        project, workspace = self._session.project, self._session.workspace
        return (self._place(PlaceKind.PROJECT, project), self._place(PlaceKind.WORKSPACE, workspace))

    def places(self, key: StepKey) -> tuple[Place, ...]:
        """The folders of a step as the next run has them: a checkout's sources (one's own checkout, else in the
        workspace); a build's sources, build folders (each configuration's, or one), install and deploy; another
        step's folders it writes."""
        found = self._session.steps(self._edited(), None, self._choices())
        steps = {s.key: s for s in found.value or ()}
        step = steps.get(key)
        if step is None:
            return ()
        workspace = self._session.workspace
        if isinstance(step, Checkout):
            return (self._place(PlaceKind.SOURCES, step.local_path or workspace / step.folder),)
        if isinstance(step, CsCMakeBuild):
            source = self._source_of(step, steps.values())
            variant = step.variant.name if step.variant is not None else None
            places = [self._place(PlaceKind.SOURCES, source, source=source, variant=variant)] if source else []
            configurations: tuple[Configuration | None, ...] = (None,) if step.multi_config else step.configurations()
            for configuration in configurations:
                folder = step.build_folder(configuration or step.configurations()[0])
                if folder is not None:
                    places.append(
                        self._place(PlaceKind.BUILD, workspace / folder, configuration, source=source, variant=variant)
                    )
            for kind, folder in ((PlaceKind.INSTALL, step.install_folder), (PlaceKind.DEPLOY, step.deploy_folder)):
                if folder is not None:
                    places.append(self._place(kind, workspace / folder))
            return tuple(places)
        folders = dict.fromkeys(c.resource.path for c in step.claims() if isinstance(c.resource, Folder))
        return tuple(self._place(PlaceKind.OUTPUT, workspace / f) for f in folders)

    def open_place(self, tool: Tool, place: Place) -> Request:
        """``place`` opened by ``tool`` (started on its own, never waited for); refused when it is not there."""
        if not place.there:
            return Refused((Diagnostic.error(ViewCode.PLACE_MISSING, f"{place.path} is not there yet"),))
        launch = launch_for(tool, place.path, project=self._session.project, source=place.source, variant=place.variant)
        if launch is None:
            return Refused((Diagnostic.error(ViewCode.TOOL_MISSING, f"no {tool.value} found on this host"),))
        try:
            self._start_program(launch.command, launch.cwd, launch.env)
        except OSError as e:
            return Refused((Diagnostic.error(ViewCode.TOOL_MISSING, f"{' '.join(launch.command)}: {e}"),))
        return Done(f"{place.path} opened ({tool.value})")

    def _place(
        self,
        kind: PlaceKind,
        path: Path,
        configuration: Configuration | None = None,
        *,
        source: Path | None = None,
        variant: str | None = None,
    ) -> Place:
        there = path.is_dir()
        project = self._session.project
        tools = tuple(
            t
            for t in Tool
            if there
            and (t is not Tool.IDE or kind is PlaceKind.BUILD)
            and launch_for(t, path, project=project, source=source, variant=variant) is not None
        )
        return Place(kind, path, there, tools, configuration, source, variant)

    def _source_of(self, build: CsCMakeBuild, steps: Collection[Step]) -> Path | None:
        match build.source:
            case FromCheckout(step_id=step_id):
                checkout = next((s for s in steps if isinstance(s, Checkout) and s.id == step_id), None)
                if checkout is None:
                    return None
                return checkout.local_path or self._session.workspace / checkout.folder
            case _:
                return self._session.project

    @property
    def moving(self) -> bool:
        """The workspace is being moved (on a thread)."""
        with self._lock:
            return self._moving

    @property
    def deleting(self) -> bool:
        """A clean's places are still being deleted (on a thread)."""
        with self._lock:
            return bool(self._deleting)

    @property
    def running(self) -> bool:
        with self._lock:
            return self._run.phase.active

    def wait(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for the run to end; True when no run is going on."""
        with self._lock:
            running = self._running
        return running is None or running.wait(timeout)

    # --- the commands' parts ---

    def may_leave(self) -> Refused | None:
        """Another project opened in place of this one: refused while a run goes on (stopped first, never left
        behind)."""
        with self._lock:
            if self._moving:
                return self._moving_refused()
        return self._busy() if self.running else None

    def _busy(self) -> Refused:
        return Refused((Diagnostic.error(ViewCode.BUSY, "a run is going on", hint="stop it, or wait for its end"),))

    def _read_only(self) -> Refused:
        return Refused(
            (Diagnostic.error(ViewCode.READ_ONLY, "a past run is shown: read only", hint="show the live run"),)
        )

    def _moving_refused(self) -> Refused:
        return Refused((Diagnostic.error(ViewCode.MOVING, "the workspace is being moved", hint="wait for the end"),))

    def _refused(self) -> Refused | None:
        """Why no command can start now: a past run shown, a run going on, the workspace being moved."""
        with self._lock:
            if self._moving:
                return self._moving_refused()
            if self._viewed is not None:
                return self._read_only()
            return self._busy() if self._run.phase.active else None

    def _steps(self, keys: tuple[StepKey, ...], profile: Profile) -> Request:
        unknown = [k for k in keys if k not in self._rows]
        if unknown or not keys:
            what = ", ".join(repr(k.describe()) for k in unknown) or "nothing"
            return Refused((Diagnostic.error(ViewCode.STEP_UNKNOWN, f"no step {what} in the recipe"),))
        refused = self._refused()
        if refused is not None:
            return refused
        return self._launch(self._session.plan_for(profile, None, self._choices()))

    def _choices(self) -> dict[str, CheckoutChoice]:
        with self._lock:
            return dict(self._chosen)

    def _with_modes(self, profile: Profile) -> Profile:
        """A retry or an extra keeps the checkout modes of the profile previewed or run."""
        with self._lock:
            edited = self._edited()
            checkouts = edited.checkouts if edited is not None else ()
        return dataclasses.replace(profile, checkouts=checkouts)

    def _refresh_checkouts(self, *, disk: bool, baseline: str | None = None) -> None:
        """Each checkout's row: how the next run does it; ``disk``: also its state on disk read again (git, outside
        the lock). ``baseline``: what the states read now are (``the last run``): a later change on disk is shown as
        one since then. A choice made while the disk is read: the rows drawn again with it (never with the older
        choices)."""
        while not self._refresh_once(disk=disk, baseline=baseline):
            disk, baseline = False, None  # what was read is kept: only the folders the new choices name are read

    def _refresh_once(self, *, disk: bool, baseline: str | None) -> bool:
        """``_refresh_checkouts`` with the choices of now; False: they changed meanwhile, the rows not drawn."""
        with self._lock:
            profile, choices = self._edited(), self._choices()
        steps = self._session.steps(profile, None, choices).value
        if steps is None:  # a choice for no checkout: the plan says it
            return True
        checkouts = [s for s in steps if isinstance(s, Checkout)]
        with self._lock:
            unread = [s for s in checkouts if _stale(self._on_disk.get(s.key), s)]
        read = checkout_states(checkouts if disk else unread, self._session.workspace)
        built = build_states(steps, self._session.workspace) if disk else []  # files only: instant
        recipe = {s.key: s for s in self._session.recipe.steps if isinstance(s, Checkout)}
        origins = self._session.origins(profile, None, choices)
        below = {s.key: s for s in self._session.steps(profile).value or () if isinstance(s, Checkout)}
        origins_below = self._session.origins(profile)
        with self._lock:
            self._on_disk |= {state.step.key: state for state in read}
            if baseline is not None:
                self._baseline = {key: describe_state(state) for key, state in self._on_disk.items()}
                self._baseline_when = baseline
            if (self._edited(), self._choices()) != (profile, choices):
                return False
            for step in checkouts:
                row = self._rows[step.key]
                state = dataclasses.replace(self._on_disk[step.key], step=step)
                chosen = self._chosen.get(step.id, CheckoutChoice())
                checkout = CheckoutRow(
                    ref=step.ref,
                    mode=step.mode,
                    chosen=chosen.mode,
                    depth=step.depth,
                    chosen_depth=chosen.depth,
                    chosen_ref=chosen.ref,
                    chosen_path=chosen.local_path,
                    chosen_workspace=chosen.recipe_folder,
                    known_refs=state.known_refs,
                    local_path=step.local_path,
                    on_disk=describe_state(state),
                    changed_on_disk=_since(self._baseline.get(step.key), describe_state(state), self._baseline_when),
                    view=checkout_view(state, recipe[step.key], origins.get(step.id)),
                    defaults=checkout_view(
                        dataclasses.replace(state, step=below.get(step.key, step)),
                        recipe[step.key],
                        origins_below.get(step.id),
                    ),
                )
                if checkout != row.checkout:
                    self._update(dataclasses.replace(row, checkout=checkout))
            for build in built:
                row = self._rows[build.step.key]
                if build != row.build:
                    self._update(dataclasses.replace(row, build=build))
        return True

    def _launch(self, planned: Result[Plan]) -> Request:
        plan = planned.value
        if plan is None:
            return Refused(planned.diagnostics)
        destructive = destructive_actions(plan)
        if destructive:
            question = "destructive: " + ", ".join(destructive) + ". Go on?"
            return Confirm(question, lambda: self._start(plan, planned.diagnostics))
        return self._start(plan, planned.diagnostics)

    def _start(self, plan: Plan, warnings: tuple[Diagnostic, ...]) -> Request:
        origins = self._session.origins(plan.profile, None, self._choices())
        with self._lock:
            refused = self._refused()  # asked again: a confirmation may be answered after another command
            if refused is not None:
                return refused
            self._apply_plan(plan, status=True)
            for entry in plan.entries:
                row = self._rows[entry.step.key]
                used = _ran_with(entry.step, origins.get(entry.step.id, {}))
                self._rows[entry.step.key] = dataclasses.replace(row, ran_with=used)
            self._planned = warnings
            self._run = RunView(phase=RunPhase.RUNNING, profile=plan.profile.name, diagnostics=warnings)
            self._running, self._stop_asked = None, False
        self._notify()
        try:
            running = self._session.start(plan, [self._on_event], origins=origins)
        except Exception as e:  # the guard of a UI command (B19)
            diagnostic = self._report("the start of a run", e)
            with self._lock:
                self._run = dataclasses.replace(self._run, phase=RunPhase.FAILED, diagnostics=(*warnings, diagnostic))
                self._pending.run = True
            self._notify()
            return Refused((diagnostic,))
        with self._lock:
            self._running = running
            stop = self._stop_asked
        if stop:
            running.stop()
        return Started(running.run_id)

    def _clean(self) -> Request:
        refused = self._refused()
        if refused is not None:
            return refused
        deleted = self._session.history.clean()
        with self._lock:
            self._load_last()
            self._pending.everything = True
        self._notify()
        return Done(f"{deleted} run(s) deleted")

    def _apply_plan(self, plan: Plan, *, status: bool) -> None:
        """The plan's decisions on every row; ``status``: a new run, the rows and the logs start over."""
        for entry in plan.entries:
            row = self._rows[entry.step.key]
            if status:
                row = row.fresh()
                row = dataclasses.replace(
                    row, status=StepStatus.PENDING if isinstance(entry.decision, Selected) else None
                )
                self._logs[row.key].clear()
            self._rows[row.key] = dataclasses.replace(row, decision=entry.decision)
        self._pending.everything = True
        self._keep_selection_shown()
        if status:
            self._pending.lines.clear()

    def _load_last(self) -> None:
        """The last outcome of each step, from the history (newest run first)."""
        listed = self._session.history.runs()
        self._history = listed.diagnostics
        self._runs = listed.value or ()
        keys = {key.describe(): key for key in self._rows}
        last: dict[StepKey, LastOutcome] = {}
        for run in listed.value or ():
            in_run: dict[StepKey, LastOutcome] = {}
            for step in run.steps:
                key = keys.get(step.label)
                if key is not None and step.outcome is not StepOutcome.SKIPPED:
                    in_run[key] = LastOutcome(outcome=step.outcome, run_id=run.run_id, action=step.action)
            for key, outcome in in_run.items():
                last.setdefault(key, outcome)
        for key, row in self._rows.items():
            self._rows[key] = dataclasses.replace(row, last=last.get(key))

    # --- the events of the run ---

    def _on_event(self, event: RunEvent) -> None:
        """The sink of the run, on its worker thread; guarded: a bug here is a notice, the UI keeps up (B19)."""
        with self._lock:
            try:
                self._fold(event)
            except Exception as e:
                diagnostic = self._report(f"the view-model, on {type(event).__name__}", e)
                self._run = dataclasses.replace(self._run, notices=(*self._run.notices, diagnostic))
                self._pending.run = True
        if isinstance(event, RunFinished):  # the checkouts as the run left them
            try:
                self._refresh_checkouts(disk=True, baseline="the last run")
            except Exception as e:
                diagnostic = self._report("the view-model, reading the checkouts", e)
                with self._lock:
                    self._run = dataclasses.replace(self._run, notices=(*self._run.notices, diagnostic))
                    self._pending.run = True
        self._notify()

    def _fold(self, event: RunEvent) -> None:
        match event:
            case RunStarted(run_id=run_id):
                self._run = dataclasses.replace(self._run, run_id=run_id)
                self._pending.run = True
            case StepStarted(step=step, action=action):
                self._update(dataclasses.replace(self._rows[step], status=StepStatus.RUNNING, action=action))
                self._pending.started.append(step)
                if self._follow and self._viewed is None:  # even when it ends at once: a fast step is still shown
                    self._move_selection(step)
            case StepOutput(step=step, line=line, stream=stream):
                row = self._rows[step]
                logged = LogLine(action=row.action or "", text=line, stream=stream)
                log = self._logs[step]
                if len(log) == log.maxlen:
                    self._rows[step] = dataclasses.replace(row, log_dropped=row.log_dropped + 1)
                log.append(logged)
                self._pending.lines.setdefault(step, deque(maxlen=LOG_LINES)).append(logged)
            case StepFinished():
                row = self._rows[event.step]
                self._update(
                    dataclasses.replace(
                        row,
                        status=_FINISHED[event.status][0],
                        duration_s=(row.duration_s or 0.0) + event.duration_s,
                        diagnostics=(*row.diagnostics, *event.diagnostics),
                    )
                )
            case StepSkipped(step=step, reason=reason):
                self._update(dataclasses.replace(self._rows[step], status=StepStatus.SKIPPED, skip_reason=reason))
            case StepReused(step=step, by=by):
                self._update(dataclasses.replace(self._rows[step], status=StepStatus.REUSED, reused_by=by))
            case RunNotice(diagnostic=diagnostic):
                self._run = dataclasses.replace(self._run, notices=(*self._run.notices, diagnostic))
                self._pending.run = True
            case RunFinished(status=status, duration_s=duration_s, diagnostics=diagnostics):
                self._run = dataclasses.replace(
                    self._run,
                    phase=_FINISHED[status][1],
                    duration_s=duration_s,
                    diagnostics=(*self._run.diagnostics, *diagnostics),
                )
                self._load_last()  # the record of this run is written: it is the last one now
                self._pending.everything = True
            case _:  # pragma: no cover - mypy proves every event is matched
                assert_never(event)

    def _update(self, row: StepRow) -> None:
        self._rows[row.key] = row
        self._pending.steps.add(row.key)

    # --- waking the UI ---

    def _notify(self) -> None:
        """Wake the UI when there is something to take; once until it takes it."""
        with self._lock:
            wake = self._wake if not self._pending.empty and not self._pending.woken else None
            if wake is not None:
                self._pending.woken = True
        if wake is None:
            return
        try:
            wake()
        except Exception as e:  # the UI's callback: dropped, said in the notices (B19)
            diagnostic = self._report("the wake-up of the UI", e)
            with self._lock:
                self._wake = None
                self._run = dataclasses.replace(self._run, notices=(*self._run.notices, diagnostic))
                self._pending.run = True

    def _report(self, where: str, error: Exception) -> Diagnostic:
        report = write_bug_report(self._session.workspace, where, error, traceback.format_exc(), ())
        return internal_error(where, error, report)


_OUTCOMES = {
    StepOutcome.SUCCESS: StepStatus.SUCCESS,
    StepOutcome.FAILED: StepStatus.FAILED,
    StepOutcome.INTERRUPTED: StepStatus.INTERRUPTED,
    StepOutcome.SKIPPED: StepStatus.SKIPPED,
    StepOutcome.REUSED: StepStatus.REUSED,
}
_STATES = {
    RunState.RUNNING: RunPhase.UNFINISHED,
    RunState.SUCCESS: RunPhase.SUCCESS,
    RunState.FAILED: RunPhase.FAILED,
    RunState.INTERRUPTED: RunPhase.INTERRUPTED,
}


def _skip_reason(text: str | None) -> SkipReason | None:
    return next((r for r in SkipReason if r.value == text), None)


@dataclass(frozen=True, kw_only=True)
class _Viewed:
    """A past run as the view-model shows it: rows and a run view from its record (display only, B17)."""

    record: RecordedRun
    run: RunView
    rows: dict[StepKey, StepRow]
    entries: dict[StepKey, tuple[RecordedStep, ...]]

    @staticmethod
    def of(record: RecordedRun, live: Mapping[StepKey, StepRow]) -> "_Viewed":
        keys = {key.describe(): key for key in live}
        entries: dict[StepKey, list[RecordedStep]] = {}
        missing: list[str] = []
        for step in record.steps:
            key = keys.get(step.label)
            if key is None:
                missing.append(step.label)
            else:
                entries.setdefault(key, []).append(step)
        rows: dict[StepKey, StepRow] = {}
        for key, row in live.items():
            base = dataclasses.replace(row.fresh(), ran_with=record.settings.get(key.describe(), ()))
            steps = entries.get(key)
            if not steps:
                rows[key] = base
                continue
            durations = [s.duration_s for s in steps if s.duration_s is not None]
            rows[key] = dataclasses.replace(
                base,
                status=_OUTCOMES[steps[-1].outcome],
                action=steps[-1].action,
                duration_s=sum(durations) if durations else None,
                diagnostics=tuple(d for s in steps for d in s.diagnostics),
                skip_reason=_skip_reason(steps[-1].reason),
                reused_by=keys.get(steps[-1].by or ""),
            )
        notes: tuple[Shown, ...] = ()
        if missing:
            gone = ", ".join(sorted(set(missing)))
            notes = (
                Diagnostic.warning(ViewCode.STEP_NOT_IN_RECIPE, f"steps of this run no longer in the recipe: {gone}"),
            )
        run = RunView(
            phase=_STATES[record.state],
            run_id=record.run_id,
            profile=record.profile,
            duration_s=record.duration_s,
            diagnostics=(*record.diagnostics, *notes),
            notices=record.notices,
        )
        return _Viewed(record=record, run=run, rows=rows, entries={k: tuple(v) for k, v in entries.items()})


def _read_logs(steps: tuple[RecordedStep, ...]) -> tuple[LogLine, ...]:
    """The last ``LOG_LINES`` lines of the log files of a past step, action after action."""
    lines: deque[LogLine] = deque(maxlen=LOG_LINES)
    for step in steps:
        if step.log is None:
            continue
        action = step.action or ""
        try:
            text = step.log.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            lines.append(LogLine(action=action, text=f"log {step.log}: {e.strerror or e}", stream=Stream.STDERR))
            continue
        lines.extend(LogLine(action=action, text=line) for line in text.splitlines())
    return tuple(lines)


def _stale(state: CheckoutState | None, step: Checkout) -> bool:
    """Not read yet, or read for another ref or folder: whether it is at its ref depends on the ref."""
    return state is None or state.step.ref != step.ref or state.step.local_path != step.local_path


def _since(before: str | None, now: str, when: str) -> str | None:
    """``since the last run: was branch main @ …, clean``; ``None``: unchanged, or not read before."""
    return f"since {when}: was {before}" if before is not None and before != now else None


def _ran_with(step: Step, origins: Mapping[str, Origin]) -> tuple[RecordedSetting, ...]:
    """What a run of ``step`` uses, as its record keeps it."""
    return tuple(
        RecordedSetting(n, v, origins[key].where if (key := chosen_by(n)) in origins else FROM_RECIPE)
        for n, v in step.settings()
    )


def saved_on() -> str:
    return "saved by csorchestrator on " + datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


def _without(profile: Profile, dropped: Collection[str]) -> Profile:
    """``profile`` without its choices for the checkouts ``dropped``."""
    return dataclasses.replace(profile, checkouts=tuple((i, c) for i, c in profile.checkouts if i not in dropped))


@dataclass(frozen=True)
class ProviderPick:
    """A provider's variant taken for a consumer's that is not the consumer's own: its provide step, what was taken,
    why, the trail that reached it."""

    key: StepKey
    note: PickedNote


def provider_picks(state: ViewState) -> tuple[ProviderPick, ...] | None:
    """The picks of the provide steps in view, in the order of the steps; ``None``: the recipe has no provide step
    (no summary to show). A note that cannot be read into its parts: all of it as what was taken."""
    if not any(key.id == PROVIDE_ID for key in state.rows):
        return None
    return tuple(
        ProviderPick(key, read_picked(d.message) or PickedNote(d.message, "", ""))
        for key, row in state.rows.items()
        if key.id == PROVIDE_ID and state.in_view(key)
        for d in row.diagnostics
        if str(d.code) == ProvidingCode.PICKED
    )
