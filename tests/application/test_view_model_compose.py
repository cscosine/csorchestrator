"""The view-model composing profiles: the selected steps saved as a profile, added to or removed from one's own."""

from pathlib import Path

from csorchestrator.application import presentation
from csorchestrator.application.session import Session
from csorchestrator.application.view_model import Done, Refused, RunViewModel, ViewCode
from csorchestrator.domain.plan import Selected
from csorchestrator.engine.profiles import LOCAL_FILE
from csorchestrator.toolbox.cscmake import RELEASE
from tests.application.shells import BUILDS_RECIPE, ONE, PLAIN, TWICE_CLANG, TWICE_GCC, TWO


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


def test_the_selected_steps_saved_as_a_profile(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    vm.set_configuration(RELEASE, False)
    assert isinstance(vm.save_selection("mine", ONE, PLAIN), Done)
    state = vm.state()
    assert state.profile == "mine" and state.own and not state.unsaved
    assert _runs(vm) == {"one", "plain"}
    text = (vm._session.project / LOCAL_FILE).read_text(encoding="utf-8")
    assert '{ step = "one", configurations = ["debug"] }' in text  # the configurations on: debug alone
    assert '{ step = "plain" }' in text
    assert _codes(vm.save_selection("other")) == [ViewCode.STEP_UNKNOWN]  # nothing selected


def test_steps_added_to_and_removed_from_ones_own_profile(tmp_path: Path) -> None:
    vm = _vm(tmp_path, '[profiles.mine]\nselect = [{ step = "one" }]\n')
    vm.preview("mine")
    vm.select(TWO)
    state = vm.state()
    assert state.addable and not state.removable
    assert presentation.ProfileAction.ADD in {a for a, _, _ in presentation.profile_actions(state)}
    vm.set_configuration(RELEASE, False)
    assert vm.add_to_profile(TWO) == Done("added to profile mine: two")
    assert _runs(vm) == {"one", "two"} and vm.state().unsaved  # not saved yet, like a choice
    assert _codes(vm.add_to_profile(TWO)) == [ViewCode.IN_PROFILE]
    assert vm.remove_from_profile(ONE) == Done("removed from profile mine: one")
    assert _runs(vm) == {"two"}
    assert _codes(vm.remove_from_profile(ONE)) == [ViewCode.NOT_IN_PROFILE]
    assert _codes(vm.remove_from_profile(TWO)) == [ViewCode.PROFILE_EMPTY]  # never a profile of nothing
    assert isinstance(vm.overwrite_profile(), Done)
    text = (vm._session.project / LOCAL_FILE).read_text(encoding="utf-8")
    assert '{ step = "two", configurations = ["paranoid"] }' in text and '"one"' not in text
    assert not vm.state().unsaved


def test_discard_takes_the_profile_back_as_saved(tmp_path: Path) -> None:
    vm = _vm(tmp_path, '[profiles.mine]\nselect = [{ step = "one" }]\n')
    vm.preview("mine")
    vm.add_to_profile(PLAIN)
    assert _runs(vm) == {"one", "plain"}
    vm.discard_choices()
    assert _runs(vm) == {"one"} and not vm.state().unsaved
    vm.add_to_profile(PLAIN)
    vm.preview("all")  # another profile: the edits are dropped
    vm.preview("mine")
    assert _runs(vm) == {"one"}


def test_a_step_of_a_wider_selection_is_refused_or_narrowed(tmp_path: Path) -> None:
    vm = _vm(tmp_path, '[profiles.mine]\nselect = [{ tag = "twice" }, { step = "one" }]\n')
    vm.preview("mine")
    refused = vm.remove_from_profile(TWICE_GCC)
    assert isinstance(refused, Refused)
    [diagnostic] = refused.diagnostics
    assert diagnostic.code == ViewCode.SELECTED_BY
    assert diagnostic.message == "twice [gcc] is selected by tag 'twice' in profile mine"
    assert _runs(vm) == {"one", "twice [gcc]", "twice [clang]"}  # nothing changed

    vm = _vm(tmp_path, '[profiles.mine]\nselect = [{ step = "twice" }, { step = "one" }]\n')
    vm.preview("mine")
    assert isinstance(vm.remove_from_profile(TWICE_GCC), Done)  # by its id: the other variant stays
    assert _runs(vm) == {"one", "twice [clang]"}
    vm.overwrite_profile()
    text = (vm._session.project / LOCAL_FILE).read_text(encoding="utf-8")
    assert '{ step = "twice", variants = ["clang"] }' in text
    assert isinstance(vm.remove_from_profile(TWICE_CLANG), Done)
    assert _runs(vm) == {"one"}


def test_only_ones_own_profile_is_changed(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    vm.preview("all")
    vm.select(ONE)
    state = vm.state()
    assert not state.addable and not state.removable  # the recipe's profile: read only
    actions = {a for a, _, _ in presentation.profile_actions(state)}
    assert presentation.ProfileAction.SAVE_SELECTION in actions and presentation.ProfileAction.REMOVE not in actions
    assert _codes(vm.remove_from_profile(ONE)) == [ViewCode.NOT_OWN]
    assert _codes(vm.add_to_profile(ONE)) == [ViewCode.NOT_OWN]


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
