"""Composing profiles: the profile editor (a new profile of the selected steps, one's own edited, the recipe's read
only), and the tree showing only what runs."""

from pathlib import Path

from csorchestrator.application import presentation
from csorchestrator.application.presentation import Tone
from csorchestrator.application.profile_editor import Coverage, EditorCode, LineKind, ProfileEditor
from csorchestrator.application.session import Session
from csorchestrator.application.view_model import Confirm, Done, Refused, RunViewModel, ViewCode
from csorchestrator.domain.configuration import OnlyConfigurations
from csorchestrator.domain.plan import Selected
from csorchestrator.domain.profile import DEFAULT, NamedActions, OnlyVariants, StepTarget, TagTarget
from csorchestrator.engine.profiles import LOCAL_FILE
from csorchestrator.toolbox.cscmake import RELEASE
from tests.application.shells import BUILDS_RECIPE, ONE, PARANOID, TWO


def _vm(tmp_path: Path, local: str = "") -> RunViewModel:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    if local:
        (project / LOCAL_FILE).write_text(local, encoding="utf-8")
    session = Session.open(BUILDS_RECIPE, project, tmp_path / "workspace").value
    assert session is not None
    return RunViewModel(session)


def _runs(vm: RunViewModel) -> set[str]:
    state = vm.state()
    return {k.describe() for k, row in state.rows.items() if isinstance(row.decision, Selected)}


def _codes(request: object) -> list[str]:
    assert isinstance(request, Refused)
    return [d.code for d in request.diagnostics]


def test_only_what_runs(tmp_path: Path) -> None:
    vm = _vm(tmp_path, '[profiles.mine]\nselect = [{ step = "one" }]\n')
    vm.preview("mine")
    state = vm.state()
    assert not state.only_running and all(state.shown(k) for k in state.rows)
    vm.select(TWO)
    vm.set_only_running(True)
    state = vm.state()
    assert state.only_running and [k for k in state.rows if state.shown(k)] == [ONE]
    assert state.selected == (ONE,)  # the selection hidden: on the first step shown
    changes = vm.take_changes()
    assert changes.everything and changes.selection  # the tree drawn again, the selection shown


def _editor(vm: RunViewModel, *, new: bool = False) -> ProfileEditor:
    editor = ProfileEditor.open(vm, new=new)
    assert isinstance(editor, ProfileEditor)
    return editor


def _text(vm: RunViewModel) -> str:
    return (vm._session.project / LOCAL_FILE).read_text(encoding="utf-8")


def test_a_new_profile_from_the_current_one(tmp_path: Path) -> None:
    """New… copies the current profile, the recipe's too, unnamed until Save as…; Edit… is one's own only."""
    vm = _vm(tmp_path)
    assert presentation.ProfileAction.EDIT not in {a for a, _, _ in presentation.profile_actions(vm.state())}
    assert _codes(ProfileEditor.open(vm, new=False)) == [ViewCode.NOT_OWN]
    editor = _editor(vm, new=True)
    state = editor.state()
    assert state.name is None and state.changed and not state.can_save and state.can_save_as
    assert [presentation.selection_line(s) for s in state.selections] == ["every step · default action"]
    editor.remove()
    editor.pick_left(StepTarget("one"), TagTarget("twice"))  # more lines at once
    assert editor.add() == Done("step 'one', tag 'twice' added")
    assert editor.state().left == ()  # the picks cleared
    assert _codes(editor.save()) == [EditorCode.NO_NAME]
    assert editor.save_as("mine") == Done("profile mine saved")
    shown = vm.state()
    assert shown.profile == "mine" and shown.own
    assert presentation.ProfileAction.EDIT in {a for a, _, _ in presentation.profile_actions(shown)}
    assert _runs(vm) == {"one", "twice [gcc]", "twice [clang]"}
    assert '{ step = "one" }' in _text(vm) and '{ tag = "twice" }' in _text(vm)
    editor.pick_left(StepTarget("one"))
    assert _codes(editor.add()) == [EditorCode.THERE]


def test_the_profile_pane_shows_what_each_selection_runs(tmp_path: Path) -> None:
    vm = _vm(tmp_path, '[profiles.mine]\nselect = [{ tag = "twice", variants = ["gcc"] }, { step = "one" }]\n')
    vm.preview("mine")
    state = _editor(vm).state()
    assert [presentation.profile_line_text(state, line) for line in state.profile] == [
        "tag twice · default action · in gcc",
        "  ◐ twice",  # under its selection, as in the recipe: the step id, in one of its variants
        "    ● gcc",
        "one · default action",  # one line alone: nothing under it
    ]
    assert [presentation.profile_line_tone(line) for line in state.profile][:2] == [Tone.NEUTRAL, Tone.MUTED]


def test_ones_own_profile_edited(tmp_path: Path) -> None:
    vm = _vm(tmp_path, '[profiles.mine]\nselect = [{ step = "one" }]\n')
    vm.preview("mine")
    editor = _editor(vm)
    state = editor.state()
    assert state.name == "mine" and not state.changed and state.right == 0
    lines = {line.name: line for line in state.recipe}
    assert lines["one"].runs is Coverage.ALL and lines["two"].runs is Coverage.NONE
    editor.pick_left(StepTarget("two"))
    assert editor.add() == Done("step 'two' added")
    assert _codes(editor.add()) == [EditorCode.NOTHING_PICKED]  # the picks cleared by the add
    state = editor.state()
    assert state.right == 1 and state.changed and state.can_save
    assert state.form is not None
    assert [(t.value, t.on) for t in state.form.actions] == [(None, True), ("run", False), ("say", False)]
    assert [(t.value, t.on) for t in state.form.configurations] == [(RELEASE, True), (PARANOID, True)]
    assert state.form.variants == ()  # a step in no variant
    assert editor.set_configuration(PARANOID, False) is None
    assert _codes(editor.set_configuration(RELEASE, False)) == [EditorCode.LAST_ONE]
    assert editor.set_action("say", True) is None
    assert editor.state().selections[1].actions == NamedActions(("say",))
    assert editor.set_action("say", False) is None  # none named: the default again
    assert editor.state().selections[1].actions == DEFAULT
    assert editor.state().selections[1].configurations == OnlyConfigurations(frozenset({RELEASE}))
    assert vm.state().profile == "mine" and _runs(vm) == {"one"}  # nothing in the main window before Save
    assert editor.save() == Done("profile mine saved")
    assert '{ step = "two", configurations = ["release"] }' in _text(vm)
    assert _runs(vm) == {"one", "two"} and not vm.state().unsaved


def test_a_tag_is_one_selection(tmp_path: Path) -> None:
    vm = _vm(tmp_path, '[profiles.mine]\nselect = [{ tag = "twice" }, { step = "one" }]\n')
    vm.preview("mine")
    editor = _editor(vm)
    state = editor.state()
    assert [presentation.selection_line(s) for s in state.selections] == [
        "tag twice · default action",
        "one · default action",
    ]
    twice = next(line for line in state.recipe if line.kind is LineKind.STEP and line.name == "twice")
    assert twice.runs is Coverage.ALL and twice.by == (TagTarget("twice"),) and twice.highlighted
    assert presentation.recipe_line_text(twice) == "● twice  (tag 'twice')"
    assert {line.name for line in state.recipe if line.highlighted} == {"twice", "gcc", "clang"}  # the tag picked
    assert state.form is not None and [(t.value, t.on) for t in state.form.variants] == [("gcc", True), ("clang", True)]
    assert editor.set_variant("gcc", False) is None
    assert editor.state().selections[0].variants == (OnlyVariants(frozenset({"clang"})),)
    twice = next(line for line in editor.state().recipe if line.name == "twice")
    assert twice.runs is Coverage.SOME
    assert _codes(editor.set_variant("clang", False)) == [EditorCode.LAST_ONE]
    assert editor.remove() == Done("tag 'twice' removed")  # whole, never turned into its steps
    assert [presentation.selection_line(s) for s in editor.state().selections] == ["one · default action"]
    editor.remove()
    state = editor.state()
    assert state.problems and not state.can_save and not state.can_save_as  # a profile of nothing
    assert isinstance(editor.save(), Refused)


def test_the_filter_and_cancel(tmp_path: Path) -> None:
    vm = _vm(tmp_path, '[profiles.mine]\nselect = [{ step = "one" }]\n')
    vm.preview("mine")
    editor = _editor(vm)
    editor.set_filter("GCC")
    assert [(line.kind, line.name) for line in editor.state().recipe] == [
        (LineKind.STEP, "twice"),
        (LineKind.VARIANT, "gcc"),
        (LineKind.STEP, "build/fmt"),  # its variant: csv1-…-gcc-…
    ]
    editor.set_filter("twice")
    assert (LineKind.TAG, "twice") in [(line.kind, line.name) for line in editor.state().recipe]
    assert editor.cancel() is None  # nothing changed: closed at once
    editor.pick_left(StepTarget("plain"))
    editor.add()
    asked = editor.cancel()
    assert isinstance(asked, Confirm) and asked.question == "drop the edits of profile mine?"
    assert isinstance(asked.go(), Done)
    assert _runs(vm) == {"one"} and "plain" not in _text(vm)
    new = ProfileEditor.open(vm, new=True)
    assert isinstance(new, ProfileEditor) and new.state().changed  # a new profile: never saved yet
    assert new.cancel() is None  # but untouched: nothing to lose, closed at once
