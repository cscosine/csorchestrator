"""The profile editor's view-model (S2e-4b): what a profile runs, edited in a window of its own.

Left, the recipe: its groups, step ids and variants in run order, then its tags; a text filter; each line marked
with how much of it the profile runs and by which wider selection (a tag, a group, every step). Right, the profile's
selections as its file has them, each over the recipe's lines it runs: a tag selection is one entry, removed whole,
never expanded into steps. Add puts the lines picked on the left in the profile (groups, step ids, steps in one
variant, tags); Remove takes the picked selection out. The picked selection's actions, configurations and variants
are checkboxes. Nothing is saved before Save (one's own profile) or Save as… (a new one); Cancel drops everything.
A profile of the recipe is not edited: New… starts from it. The checkout choices are not the editor's: they stay
with the main window.

The shells draw ``state()`` with the words of ``presentation`` and forward the developer's input; every rule is here.
"""

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import Generic, TypeVar

from csorchestrator.application.session import Session
from csorchestrator.application.variant_names import short_variant_names
from csorchestrator.application.view_model import (
    Confirm,
    Done,
    EditorStart,
    GroupNode,
    Refused,
    Request,
    RunViewModel,
    TreeItem,
    saved_on,
)
from csorchestrator.domain.configuration import EVERY_CONFIGURATION, Configuration, OnlyConfigurations
from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.profile import (
    DEFAULT,
    AllSteps,
    DefaultAction,
    GroupTarget,
    KeyTarget,
    NamedActions,
    OnlyVariants,
    Profile,
    Selection,
    StepTarget,
    TagTarget,
    Target,
)
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Step

T = TypeVar("T")

Saved = Callable[[Session, str], Request]
"""The main window told that a profile was saved (the session with it, its name): it shows that profile then."""


NAMED_ADDS = 3
"""More lines added at once than this: counted, not named."""


class EditorCode(StrEnum):
    NOTHING_PICKED = "editor.nothing-picked"
    THERE = "editor.there"
    LAST_ONE = "editor.last-one"
    NO_NAME = "editor.no-name"


class LineKind(Enum):
    GROUP = "group"
    STEP = "step"  # a step id: in every variant it has
    VARIANT = "variant"  # a step id in one variant
    TAGS = "tags"  # the heading of the tags: nothing to pick
    TAG = "tag"


class Coverage(Enum):
    """How much of a line the profile runs."""

    NONE = "none"
    SOME = "some"
    ALL = "all"


@dataclass(frozen=True)
class RecipeLine:
    """A line of the recipe pane: ``name`` is a group, a step id, a variant or a tag; ``target`` what Add puts in
    the profile (``None``: a heading)."""

    kind: LineKind
    name: str
    depth: int
    target: Target | None
    keys: tuple[StepKey, ...]
    runs: Coverage = Coverage.NONE
    by: tuple[Target, ...] = ()  # the wider targets (tag, group, every step) of the selections running its steps
    highlighted: bool = False  # one of the steps of the selection picked on the right


@dataclass(frozen=True)
class Toggle(Generic[T]):
    value: T
    on: bool


@dataclass(frozen=True)
class SelectionForm:
    """The picked selection's checkboxes: ``actions`` (``None``: the default action of each step, then the actions
    every step it picks has), ``configurations`` (of the steps it picks), ``variants`` (of the steps it picks, when
    more than one)."""

    actions: tuple[Toggle[str | None], ...]
    configurations: tuple[Toggle[Configuration], ...]
    variants: tuple[Toggle[str], ...]


@dataclass(frozen=True)
class ProfileLine:
    """A line of the profile pane: a selection (``line`` none), or one of the recipe's lines it runs, under it (one
    level deeper; ``runs`` how much of that line it runs)."""

    selection: int
    line: RecipeLine | None = None


@dataclass(frozen=True)
class EditorState:
    name: str | None  # none: a new profile, not named before Save as…
    changed: bool
    filter: str
    recipe: tuple[RecipeLine, ...]  # the lines the filter shows
    selections: tuple[Selection, ...]
    profile: tuple[ProfileLine, ...]  # the selections, each over the recipe's lines it runs
    left: tuple[Target, ...]  # the lines picked on the left
    right: int | None  # the selection picked on the right
    form: SelectionForm | None  # of the selection picked on the right
    problems: tuple[Diagnostic, ...]  # what keeps the profile from running
    variant_names: Mapping[str, str]  # each variant's short name (``application.variant_names``)

    @property
    def can_add(self) -> bool:
        return bool(self.left)

    @property
    def can_remove(self) -> bool:
        return self.right is not None

    @property
    def can_save(self) -> bool:
        return self.name is not None and self.changed and not self.problems

    @property
    def can_save_as(self) -> bool:
        return not self.problems


class ProfileEditor:
    def __init__(
        self,
        session: Session,
        steps: Sequence[Step],
        tree: tuple[TreeItem, ...],
        profile: Profile,
        *,
        new: bool,
        saved: Saved,
    ) -> None:
        """``profile``: the one edited, one's own, as saved (``new``: a starting point, never saved under its name)."""
        self._session = session
        self._steps = tuple(steps)
        self._tree = tree
        self._base = profile
        self._new = new
        self._saved = saved
        self._selections = list(profile.selections)
        self._filter = ""
        self._left: tuple[Target, ...] = ()
        self._right: int | None = 0 if self._selections else None
        self._short = short_variant_names(v.name for s in self._steps for v in s.scope.variants())

    @staticmethod
    def open(vm: RunViewModel, *, new: bool) -> "ProfileEditor | Refused":
        """The editor of the main window's current profile, one's own (``new``: a new one, from it)."""
        start = vm.editing(new=new)
        if isinstance(start, Refused):
            return start
        return ProfileEditor.of(start, vm.profile_saved)

    @staticmethod
    def of(start: EditorStart, saved: Saved) -> "ProfileEditor":
        return ProfileEditor(
            start.session,
            start.steps,
            start.tree,
            start.profile,
            new=start.new,
            saved=saved,
        )

    # --- what the shells draw ---

    def state(self) -> EditorState:
        picked = self._picked_keys()
        return EditorState(
            name=None if self._new else self._base.name,
            changed=self._new or self._edited,
            filter=self._filter,
            recipe=self._recipe(picked),
            selections=tuple(self._selections),
            profile=self._profile_lines(),
            left=self._left,
            right=self._right,
            form=self._form(),
            problems=self._problems(),
            variant_names=self._short,
        )

    # --- the developer ---

    def set_filter(self, text: str) -> None:
        self._filter = text.strip()

    def pick_left(self, *targets: Target) -> None:
        self._left = targets

    def pick_right(self, index: int | None) -> None:
        self._right = index if index is not None and 0 <= index < len(self._selections) else None

    def add(self) -> Request:
        """The lines picked on the left in the profile (those it has not already): each its default actions, every
        configuration and variant. The left pick is cleared, the last one added picked on the right."""
        if not self._left:
            return _refused(EditorCode.NOTHING_PICKED, "pick a line of the recipe first")
        there = {s.target for s in self._selections}
        new = [t for t in self._left if t not in there]
        if not new:
            what = ", ".join(t.describe() for t in self._left)
            return _refused(EditorCode.THERE, f"the profile has {what} already")
        self._selections += [Selection(target=t) for t in new]
        self._right = len(self._selections) - 1
        self._left = ()
        if len(new) > NAMED_ADDS:
            return Done(f"{len(new)} selections added")
        return Done(", ".join(t.describe() for t in new) + " added")

    def remove(self) -> Request:
        """The selection picked on the right taken out, whole."""
        if self._right is None:
            return _refused(EditorCode.NOTHING_PICKED, "pick a selection of the profile first")
        removed = self._selections.pop(self._right)
        self._right = min(self._right, len(self._selections) - 1) if self._selections else None
        return Done(f"{removed.target.describe()} removed")

    def set_action(self, name: str | None, on: bool) -> Refused | None:
        """``None``: the default action of each step (the named ones off); a name: that action too (the default off).
        The last one is never turned off."""
        selection = self._editing()
        if isinstance(selection, Refused):
            return selection
        names = selection.actions.names if isinstance(selection.actions, NamedActions) else ()
        if name is None and not on:
            return _last("action")
        chosen = set() if name is None else (set(names) | {name}) if on else (set(names) - {name})
        order = [t.value for t in self._form_of(selection).actions if t.value is not None]
        actions = NamedActions(tuple(n for n in order if n in chosen)) if chosen else DEFAULT  # none named: the default
        self._put(dataclasses.replace(selection, actions=actions))
        return None

    def set_configuration(self, configuration: Configuration, on: bool) -> Refused | None:
        selection = self._editing()
        if isinstance(selection, Refused):
            return selection
        known = [t.value for t in self._form_of(selection).configurations]
        chosen = {t.value for t in self._form_of(selection).configurations if t.on}
        chosen = (chosen | {configuration}) if on else (chosen - {configuration})
        if not chosen:
            return _last("configuration")
        kept = EVERY_CONFIGURATION if chosen >= set(known) else OnlyConfigurations(frozenset(chosen))
        self._put(dataclasses.replace(selection, configurations=kept))
        return None

    def set_variant(self, variant: str, on: bool) -> Refused | None:
        selection = self._editing()
        if isinstance(selection, Refused):
            return selection
        known = [t.value for t in self._form_of(selection).variants]
        chosen = {t.value for t in self._form_of(selection).variants if t.on}
        chosen = (chosen | {variant}) if on else (chosen - {variant})
        if not chosen:
            return _last("variant")
        kept = () if chosen >= set(known) else (OnlyVariants(frozenset(chosen)),)
        self._put(dataclasses.replace(selection, variants=kept))
        return None

    def save(self) -> Request:
        """One's own profile overwritten with what it runs now (its checkout choices as saved)."""
        if self._new:
            return _refused(EditorCode.NO_NAME, "a new profile: Save as… names it")
        problems = self._problems()
        if problems:
            return Refused(problems)
        edited = self._session.edit_profile(self._base.name, self._profile(self._base.name), saved_on())
        return self._done(edited, self._base.name)

    def save_as(self, name: str) -> Request:
        """A new profile ``name`` of what runs now (and the checkout choices of the profile it came from)."""
        problems = self._problems()
        if problems:
            return Refused(problems)
        saved = self._session.save_profile(self._profile(name), saved_on())
        return self._done(saved, name)

    @property
    def _edited(self) -> bool:
        """The selections changed since the editor opened."""
        return tuple(self._selections) != self._base.selections

    def cancel(self) -> Request | None:
        """``None``: nothing to lose, the window closes; else asked first."""
        if not self._edited:  # a new profile untouched: nothing to lose either
            return None
        what = "the new profile" if self._new else f"the edits of profile {self._base.name}"
        return Confirm(f"drop {what}?", lambda: Done(f"{what} dropped"))

    # --- the rules ---

    def _editing(self) -> Selection | Refused:
        if self._right is None:
            return _refused(EditorCode.NOTHING_PICKED, "pick a selection of the profile first")
        return self._selections[self._right]

    def _put(self, selection: Selection) -> None:
        assert self._right is not None
        self._selections[self._right] = selection

    def _profile(self, name: str) -> Profile:
        return dataclasses.replace(
            self._base,
            name=name,
            selections=tuple(self._selections),
            description="" if self._new else self._base.description,
        )

    def _done(self, saved: Result[Session], name: str) -> Request:
        if saved.value is None:
            return Refused(saved.diagnostics)
        told = self._saved(saved.value, name)
        return told if isinstance(told, Refused) else Done(f"profile {name} saved")

    def _problems(self) -> tuple[Diagnostic, ...]:
        resolved = self._profile(self._base.name if not self._new else "new").resolve(self._steps)
        return tuple(d for d in resolved.diagnostics if d.level is Level.ERROR)

    def _form(self) -> SelectionForm | None:
        return self._form_of(self._selections[self._right]) if self._right is not None else None

    def _form_of(self, selection: Selection) -> SelectionForm:
        targeted = [s for s in self._steps if selection.target.matches(s)]
        kept = [s for s in targeted if selection.admits(s.scope)] or targeted
        common = [a.name for a in kept[0].actions] if kept else []
        for step in kept[1:]:
            names = {a.name for a in step.actions}
            common = [n for n in common if n in names]
        named = selection.actions.names if isinstance(selection.actions, NamedActions) else ()
        actions = (
            Toggle[str | None](None, isinstance(selection.actions, DefaultAction)),
            *(Toggle[str | None](n, n in named) for n in common),
        )
        configurations: list[Configuration] = []
        for step in kept:
            configurations += [c for c in step.configurations() if c not in configurations]
        on = set(selection.configurations.choose(configurations))
        variants: list[str] = []
        if not isinstance(selection.target, KeyTarget):
            for step in targeted:
                variants += sorted(v.name for v in step.scope.variants() if v.name not in variants)
        admitted = {v.name for s in targeted if selection.admits(s.scope) for v in s.scope.variants()}
        return SelectionForm(
            actions=actions,
            configurations=tuple(Toggle(c, c in on) for c in configurations),
            variants=tuple(Toggle(v, v in admitted) for v in variants) if len(variants) > 1 else (),
        )

    def _runs(self, step: Step) -> tuple[Selection, ...]:
        return tuple(s for s in self._selections if s.target.matches(step) and s.admits(step.scope))

    def _picked_keys(self) -> frozenset[StepKey]:
        return self._keys_of(self._selections[self._right]) if self._right is not None else frozenset()

    def _keys_of(self, selection: Selection) -> frozenset[StepKey]:
        return frozenset(s.key for s in self._steps if selection.target.matches(s) and selection.admits(s.scope))

    def _profile_lines(self) -> tuple[ProfileLine, ...]:
        """Each selection, then the recipe's lines it runs (groups, steps, variants), as the recipe pane has them;
        none under a selection of one line alone (it says it)."""
        lines: list[ProfileLine] = []
        recipe = [line for line in self._lines() if line.kind in (LineKind.GROUP, LineKind.STEP, LineKind.VARIANT)]
        for i, selection in enumerate(self._selections):
            lines.append(ProfileLine(i))
            keys = self._keys_of(selection)
            under = [
                dataclasses.replace(
                    line,
                    depth=line.depth + 1,
                    runs=Coverage.ALL if keys >= set(line.keys) else Coverage.SOME,
                )
                for line in recipe
                if keys & set(line.keys)
            ]
            if len(under) > 1:
                lines += [ProfileLine(i, line) for line in under]
        return tuple(lines)

    def _lines(self) -> list[RecipeLine]:
        """Every line of the recipe pane, the filter not applied."""
        lines: list[RecipeLine] = []

        def step_lines(step_id: str, keys: tuple[StepKey, ...], depth: int) -> None:
            lines.append(RecipeLine(LineKind.STEP, step_id, depth, StepTarget(step_id), keys))
            if len(keys) > 1:
                for key in keys:
                    for variant in sorted(v.name for v in key.scope.variants()):
                        name = self._short.get(variant, variant)
                        lines.append(RecipeLine(LineKind.VARIANT, name, depth + 1, KeyTarget(key), (key,)))

        for item in self._tree:
            if isinstance(item, GroupNode):
                lines.append(RecipeLine(LineKind.GROUP, item.group, 0, GroupTarget(item.group), item.keys))
                for node in item.nodes:
                    step_lines(node.step_id, node.keys, 1)
            else:
                step_lines(item.step_id, item.keys, 0)
        tags = sorted({t for s in self._steps for t in s.tags})
        if tags:
            lines.append(RecipeLine(LineKind.TAGS, "", 0, None, ()))
            for tag in tags:
                keys = tuple(s.key for s in self._steps if tag in s.tags)
                lines.append(RecipeLine(LineKind.TAG, tag, 1, TagTarget(tag), keys))
        return lines

    def _recipe(self, picked: frozenset[StepKey]) -> tuple[RecipeLine, ...]:
        """The lines the filter shows, marked; the tags' heading only over a tag shown."""
        shown = [self._mark(line, picked) for line in self._lines() if self._shown(line)]
        if not any(line.kind is LineKind.TAG for line in shown):
            shown = [line for line in shown if line.kind is not LineKind.TAGS]
        return tuple(shown)

    def _shown(self, line: RecipeLine) -> bool:
        """The filter: a line naming it, or a step of a line naming it (its id, group, tags, variants)."""
        text = self._filter.casefold()
        if not text or line.kind is LineKind.TAGS:
            return True  # the heading: dropped with no tag under it
        if text in line.name.casefold():
            return True
        if line.kind is LineKind.TAG:
            return False
        for step in self._steps:
            if step.key in line.keys:
                words = [step.id, step.group or "", *step.tags, *(v.name for v in step.scope.variants())]
                if any(text in w.casefold() for w in words):
                    return True
        return False

    def _mark(self, line: RecipeLine, picked: frozenset[StepKey]) -> RecipeLine:
        steps = [s for s in self._steps if s.key in line.keys]
        running = [s for s in steps if self._runs(s)]
        runs = Coverage.NONE if not running else Coverage.ALL if len(running) == len(steps) else Coverage.SOME
        wide: list[Target] = []
        for step in running:
            for selection in self._runs(step):
                if isinstance(selection.target, TagTarget | GroupTarget | AllSteps) and selection.target not in wide:
                    wide.append(selection.target)
        picked_target = self._selections[self._right].target if self._right is not None else None
        highlighted = line.target is not None and (
            line.target == picked_target
            or (line.kind in (LineKind.STEP, LineKind.VARIANT) and bool(picked & set(line.keys)))
        )
        return dataclasses.replace(line, runs=runs, by=tuple(wide), highlighted=highlighted)


def _refused(code: EditorCode, message: str, hint: str | None = None) -> Refused:
    return Refused((Diagnostic.error(code, message, hint=hint),))


def _last(what: str) -> Refused:
    return _refused(EditorCode.LAST_ONE, f"a selection runs at least one {what}", hint="Remove it instead")
