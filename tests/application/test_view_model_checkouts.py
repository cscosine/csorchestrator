"""The view-model with checkouts: groups in the tree, the modes chosen in the session, the state on disk."""

import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from csorchestrator.application import checkouts, presentation, view_model
from csorchestrator.application.checkouts import CheckoutState, ChoiceField
from csorchestrator.application.session import Session
from csorchestrator.application.view_model import (
    RECIPE_OPTION,
    CheckoutRow,
    Confirm,
    Discard,
    Done,
    FormPlace,
    GroupNode,
    Refused,
    Reset,
    RunPhase,
    RunViewModel,
    Started,
    TreeNode,
    ViewCode,
    make_tree,
)
from csorchestrator.domain.checkout import Checkout, CheckoutMode
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.engine.clean import Area
from csorchestrator.engine.profiles import LOCAL_FILE
from tests.application.shells import ALPHA, BETA, CHECKOUTS, GAMMA, checkout_session
from tests.smoke.remotes import git


def _vm(tmp_path: Path) -> RunViewModel:
    return RunViewModel(checkout_session(tmp_path)[0])


def _finish(vm: RunViewModel, request: object) -> RunPhase:
    assert isinstance(request, Started), request
    assert vm.wait(30)
    return vm.state().run.phase


def test_only_consecutive_steps_of_a_group_are_grouped() -> None:
    def node(name: str) -> TreeNode:
        return TreeNode(name, (StepKey(name),))

    tree = make_tree(
        ((node("1"), "a"), (node("2"), "a"), (node("3"), "b"), (node("4"), "a"), (node("5"), None), (node("6"), None))
    )
    assert tree == (
        GroupNode("a", (node("1"), node("2"))),
        node("3"),  # a group of one is not a group
        node("4"),
        node("5"),
        node("6"),  # no group: never grouped
    )
    assert tree[0].keys == (StepKey("1"), StepKey("2"))


def test_a_step_of_several_variants_alone_at_the_top_is_drawn_as_a_title() -> None:
    """As a group's title (a variant's release manifest beside the groups); inside a group, or a single step: not."""
    pair = (StepKey("x", PerVariant(Variant("a"))), StepKey("x", PerVariant(Variant("b"))))
    in_group = (StepKey("y", PerVariant(Variant("a"))), StepKey("y", PerVariant(Variant("b"))))
    tree = make_tree(
        ((TreeNode("y", in_group), "g"), (TreeNode("z", (StepKey("z"),)), "g"), (TreeNode("x", pair), None))
    )
    assert tree == (
        GroupNode("g", (TreeNode("y", in_group), TreeNode("z", (StepKey("z"),)))),
        TreeNode("x", pair, title=True),
    )
    assert make_tree(((TreeNode("w", (StepKey("w"),)), None),)) == (TreeNode("w", (StepKey("w"),)),)


def test_the_checkouts_are_a_group_with_their_state(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    state = vm.state()
    group, sleep = state.tree
    assert isinstance(group, GroupNode) and group.keys == CHECKOUTS and isinstance(sleep, TreeNode)
    alpha = state.row(ALPHA).checkout
    assert alpha is not None and (alpha.ref, alpha.mode, alpha.chosen, alpha.on_disk) == (
        "main",
        CheckoutMode.UPDATE,
        None,
        "not checked out",
    )
    assert state.row(StepKey("sleep")).checkout is None
    assert _finish(vm, vm.run("all")) is RunPhase.SUCCESS
    beta = vm.state().row(BETA).checkout
    assert beta is not None and beta.on_disk.startswith("branch dev @ ")  # read again after the run


def test_the_modes_chosen_in_the_session(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    assert _finish(vm, vm.run("all")) is RunPhase.SUCCESS
    workspace = vm._session.workspace
    (workspace / "src" / "beta" / "STATUS.txt").write_text("mine", encoding="utf-8")
    assert _finish(vm, vm.run("all")) is RunPhase.FAILED  # update: beta is dirty

    vm.set_checkout_mode(CheckoutMode.KEEP, *CHECKOUTS)  # a group: all of them
    assert {vm.state().row(k).checkout.mode for k in CHECKOUTS} == {CheckoutMode.KEEP}  # type: ignore[union-attr]
    assert _finish(vm, vm.run("all")) is RunPhase.SUCCESS

    vm.set_checkout_mode(CheckoutMode.UPDATE, BETA)
    beta = vm.state().row(BETA).checkout
    assert beta is not None and (beta.mode, beta.chosen) == (CheckoutMode.UPDATE, CheckoutMode.UPDATE)
    assert _finish(vm, vm.retry(BETA)) is RunPhase.FAILED  # a retry uses the choices too

    confirm = vm.set_checkout_mode(CheckoutMode.RESET, BETA)
    assert not isinstance(confirm, Refused)
    request = vm.retry(BETA)
    assert isinstance(request, Confirm)  # reset is destructive: asked first
    assert _finish(vm, request.go()) is RunPhase.SUCCESS
    assert (workspace / "src" / "beta" / "STATUS.txt").read_text(encoding="utf-8") == "dev"

    vm.set_checkout_mode(None, *CHECKOUTS)
    beta = vm.state().row(BETA).checkout
    assert beta is not None and (beta.mode, beta.chosen) == (CheckoutMode.UPDATE, None)


def test_a_mode_for_a_step_that_is_not_a_checkout_is_refused(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    refused = vm.set_checkout_mode(CheckoutMode.KEEP, ALPHA, StepKey("sleep"))
    assert isinstance(refused, Refused) and [d.code for d in refused.diagnostics] == [ViewCode.NOT_A_CHECKOUT]
    assert vm.state().row(ALPHA).checkout.chosen is None  # type: ignore[union-attr]


def test_the_extras_of_a_group(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    assert _finish(vm, vm.run("all")) is RunPhase.SUCCESS
    git(vm._session.workspace / "src" / "alpha", "checkout", "--quiet", "-b", "feature/x")
    assert _finish(vm, vm.extra("status", *CHECKOUTS)) is RunPhase.SUCCESS
    assert any("branch feature/x" in line.text for line in vm.log(ALPHA))
    assert vm.state().row(ALPHA).checkout.on_disk.startswith("branch feature/x @")  # type: ignore[union-attr]
    request = vm.extra("reset", *CHECKOUTS)
    assert isinstance(request, Confirm) and "alpha (reset), beta (reset), gamma (reset)" in request.question


def test_choices_are_refused_on_a_past_run(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    assert _finish(vm, vm.run("all")) is RunPhase.SUCCESS
    vm.view(vm.state().runs[0].run_id)
    assert isinstance(vm.set_checkout_mode(CheckoutMode.KEEP, GAMMA), Refused)


def test_clean_the_checkouts(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    assert isinstance(vm.clean_workspace(Area.SRC), Done)  # nothing there yet
    assert _finish(vm, vm.run("all")) is RunPhase.SUCCESS
    (vm._session.workspace / "src" / "beta" / "STATUS.txt").write_text("mine", encoding="utf-8")
    asked = vm.clean_workspace(Area.SRC)
    assert isinstance(asked, Confirm) and "  src/beta: 1 modified or untracked file" in asked.question
    louder = asked.go()  # yes: then which of the kept ones to delete too
    assert isinstance(louder, Discard) and [k.path.as_posix() for k in louder.kept] == ["src/beta"]
    assert louder.kept[0].modified == ("STATUS.txt",)
    done = louder.go(())  # keep them
    assert isinstance(done, Done) and done.message == "2 deleted in the checkouts (src), 1 checkout(s) kept"
    assert vm.state().row(ALPHA).checkout.on_disk == "not checked out"  # type: ignore[union-attr]
    assert vm.state().row(BETA).checkout.on_disk.startswith("branch dev @ ")  # type: ignore[union-attr]

    louder = vm.clean_workspace(Area.SRC)  # only beta left: straight to the question about it
    assert isinstance(louder, Discard)
    done = louder.go([Path("src/beta")])  # ticked: deleted too
    assert isinstance(done, Done) and done.message == "1 deleted in the checkouts (src)"
    assert vm.state().row(BETA).checkout.on_disk == "not checked out"  # type: ignore[union-attr]
    vm.view(vm.state().runs[0].run_id)
    assert isinstance(vm.clean_workspace(Area.ALL), Refused)


def test_depth_ref_and_path_chosen_here(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    assert isinstance(vm.set_checkout_depth(1, *CHECKOUTS), Done)
    assert {vm.state().row(k).checkout.depth for k in CHECKOUTS} == {1}  # type: ignore[union-attr]
    assert vm.state().unsaved
    vm.set_checkout_ref(" dev ", ALPHA)
    alpha = vm.state().row(ALPHA).checkout
    assert alpha is not None and (alpha.ref, alpha.chosen_ref) == ("dev", "dev")
    assert alpha.view is not None
    lines = alpha.view.lines()
    assert "ref: dev (chosen here; recipe: main)" in lines
    assert "depth: the last commit (chosen here; recipe: the full history)" in lines
    assert _finish(vm, vm.run("all")) is RunPhase.SUCCESS
    assert git(vm._session.workspace / "src" / "alpha", "rev-parse", "--abbrev-ref", "HEAD") == "dev"
    assert "v0.0.1" in vm.state().row(GAMMA).checkout.known_refs  # type: ignore[union-attr]

    refused = vm.set_checkout_path(Path("relative"), BETA)
    assert isinstance(refused, Refused) and [d.code for d in refused.diagnostics] == [ViewCode.PATH_RELATIVE]
    shared = vm.set_checkout_path(tmp_path, ALPHA, BETA)
    assert isinstance(shared, Refused) and [d.code for d in shared.diagnostics] == [ViewCode.PATH_SHARED]
    mine = tmp_path / "mine"
    git(tmp_path, "clone", "--quiet", str(vm._session.workspace / "src" / "beta"), str(mine))
    vm.set_checkout_path(mine, BETA)
    beta = vm.state().row(BETA).checkout
    assert beta is not None and beta.local_path == mine and beta.view is not None
    assert f"your own checkout: {mine} (chosen here; recipe: folder src/beta)" in beta.view.lines()

    vm.set_checkout_mode(CheckoutMode.KEEP, ALPHA)
    back = vm.set_checkout_ref(None, ALPHA)  # on dev now, the recipe's main: read again for main
    alpha = vm.state().row(ALPHA).checkout
    assert alpha is not None and alpha.view is not None
    assert alpha.view.next_run.text == "kept as it is, no network; a warning: not on main"
    for command in (
        back,
        vm.set_checkout_mode(None, ALPHA),
        vm.set_checkout_path(None, BETA),
        vm.set_checkout_depth(None, *CHECKOUTS),
    ):
        assert isinstance(command, Done)
    assert not vm.state().unsaved  # every choice taken back


def test_the_choices_form_of_a_selection(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    assert vm.choices_form() is None and vm.choices_form(ALPHA, StepKey("sleep")) is None  # checkouts only
    one = vm.choices_form(ALPHA)
    assert one is not None and one.place is FormPlace.ROWS and one.enabled
    assert one.fields == (ChoiceField.REF, ChoiceField.DEPTH, ChoiceField.MODE, ChoiceField.PATH)
    assert one.options(ChoiceField.MODE) == (None, RECIPE_OPTION, *CheckoutMode)
    assert one.options(ChoiceField.DEPTH) == (None, RECIPE_OPTION, 0, 1) and one.options(ChoiceField.REF) == ()
    group = vm.choices_form(*CHECKOUTS)
    assert group is not None and group.place is FormPlace.GROUP
    assert ChoiceField.PATH not in group.fields  # one folder is one checkout

    assert vm.pick_choice(ChoiceField.MODE, None, *CHECKOUTS) is None  # the current option: nothing to do
    assert isinstance(vm.pick_choice(ChoiceField.MODE, CheckoutMode.KEEP, *CHECKOUTS), Done)
    assert isinstance(vm.pick_choice(ChoiceField.DEPTH, 1, ALPHA), Done)
    form = vm.choices_form(*CHECKOUTS)
    assert form is not None and form.mode is CheckoutMode.KEEP and form.depth is None  # alpha's alone: not shared
    assert isinstance(vm.pick_choice(ChoiceField.MODE, RECIPE_OPTION, ALPHA), Done)
    assert vm.choices_form(ALPHA).mode is CheckoutMode.UPDATE  # type: ignore[union-attr]
    wrong = vm.pick_choice(ChoiceField.DEPTH, CheckoutMode.KEEP, ALPHA)
    assert isinstance(wrong, Refused) and [d.code for d in wrong.diagnostics] == [ViewCode.OPTION_UNKNOWN]

    assert one.pending(ChoiceField.REF, " dev ") and not one.pending(ChoiceField.REF, "  ")
    assert vm.type_choice(ChoiceField.REF, "  ", ALPHA) is None  # nothing typed: nothing to do
    assert isinstance(vm.type_choice(ChoiceField.REF, " dev ", ALPHA), Done)
    form = vm.choices_form(ALPHA)
    assert form is not None and form.text(ChoiceField.REF) == "dev" and not form.pending(ChoiceField.REF, "dev")
    assert vm.type_choice(ChoiceField.REF, "dev", ALPHA) is None
    relative = vm.type_choice(ChoiceField.PATH, "relative", BETA)
    assert isinstance(relative, Refused) and [d.code for d in relative.diagnostics] == [ViewCode.PATH_RELATIVE]
    assert isinstance(vm.type_choice(ChoiceField.PATH, str(tmp_path), BETA), Done)
    assert vm.choices_form(BETA).path == str(tmp_path)  # type: ignore[union-attr]
    assert isinstance(vm.type_choice(ChoiceField.MODE, "keep", ALPHA), Refused)  # chosen from a list

    assert vm.checkout_keys() == CHECKOUTS
    assert isinstance(vm.reset_choices(Reset.DEFAULTS, ALPHA), Done)
    assert vm.choices_form(ALPHA).ref == ""  # type: ignore[union-attr]  # nothing chosen here
    assert isinstance(vm.reset_choices(Reset.UNDO, *vm.checkout_keys()), Done) and not vm.state().unsaved

    vm.undo_choices(*CHECKOUTS)
    assert _finish(vm, vm.run("all")) is RunPhase.SUCCESS
    vm.view(vm.state().runs[0].run_id)
    assert vm.choices_form(ALPHA) is None  # a past run shown: no choices


def test_save_the_choices_as_a_profile(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    vm.preview("all")
    vm.set_checkout_mode(CheckoutMode.KEEP, BETA)
    vm.set_checkout_depth(0, GAMMA)
    done = vm.save_profile("mine")
    assert isinstance(done, Done) and done.message.startswith("profile mine: ")
    state = vm.state()
    assert state.profile == "mine" and not state.unsaved and "mine" in {a.profile.name for a in state.profiles}
    beta = state.row(BETA).checkout
    assert beta is not None and (beta.mode, beta.chosen) == (CheckoutMode.KEEP, None)  # the profile's now
    text = (vm._session.project / LOCAL_FILE).read_text(encoding="utf-8")
    assert "from profile" not in text and '[profiles.mine.repos.beta]\nmode = "keep"' in text  # it stands alone
    assert "[profiles.mine.repos.gamma]\ndepth = 0" in text and state.own
    again = vm.save_profile("mine")
    assert isinstance(again, Refused) and "already a profile 'mine'" in again.diagnostics[0].message

    vm.set_checkout_ref("v0.0.1", ALPHA)  # Save: over the profile
    assert vm.state().unsaved and isinstance(vm.overwrite_profile(), Done) and not vm.state().unsaved
    assert '[profiles.mine.repos.alpha]\nref = "v0.0.1"' in (vm._session.project / LOCAL_FILE).read_text()

    assert isinstance(vm.duplicate_profile("copy"), Done) and vm.state().profile == "mine"
    assert isinstance(vm.rename_profile("renamed"), Done) and vm.state().profile == "renamed"
    names = {a.profile.name for a in vm.state().profiles}
    assert {"copy", "renamed"} <= names and "mine" not in names

    vm.set_checkout_mode(CheckoutMode.RESET, BETA)
    assert isinstance(vm.discard_choices(), Done) and not vm.state().unsaved
    beta = vm.state().row(BETA).checkout
    assert beta is not None and beta.mode is CheckoutMode.KEEP  # the profile's, as saved

    asked = vm.delete_profile()
    assert isinstance(asked, Confirm) and asked.question.startswith("delete profile renamed")
    assert isinstance(asked.go(), Done) and vm.state().profile == "all"
    assert "renamed" not in {a.profile.name for a in vm.state().profiles}
    refused = vm.delete_profile()  # all: not the developer's
    assert isinstance(refused, Refused) and refused.diagnostics[0].code is ViewCode.NOT_OWN


def test_a_run_records_the_values_it_used(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    vm.set_checkout_ref("v0.0.1", ALPHA)
    assert _finish(vm, vm.run("all")) is RunPhase.SUCCESS
    alpha = vm.state().row(ALPHA)
    used = {s.name: (s.value, s.origin) for s in alpha.ran_with}
    assert used["ref"] == ("v0.0.1", "chosen here") and used["mode"] == ("update", "recipe")
    assert used["folder"] == ("src/alpha", "recipe") and used["depth"] == ("full", "recipe")
    assert "ref: v0.0.1 (chosen here)" in presentation.step_details(alpha)
    record = vm.state().runs[0]
    assert {s.name: s.origin for s in record.settings["alpha"]}["ref"] == "chosen here"
    vm.set_checkout_ref(None, ALPHA)
    vm.view(record.run_id)  # a past run: what it used, from its record
    past = vm.state().row(ALPHA)
    assert {s.name: s.value for s in past.ran_with}["ref"] == "v0.0.1"


def test_the_recipes_values_and_undo_over_a_profile(tmp_path: Path) -> None:
    session, _ = checkout_session(tmp_path)
    mine = tmp_path / "mine"
    (session.project / LOCAL_FILE).write_text(
        "[profiles.mine]\nselect = [{ all = true }]\n"
        '[profiles.mine.repos.alpha]\nref = "dev"\nmode = "keep"\n'
        f"[profiles.mine.repos.beta]\npath = {str(mine.as_posix())!r}\n",
        encoding="utf-8",
    )
    opened = Session.open(session.recipe, session.project, session.workspace).value
    assert opened is not None
    vm = RunViewModel(opened)
    vm.preview("mine")
    alpha = vm.state().row(ALPHA)
    form = vm.choices_form(ALPHA)
    assert form is not None and presentation.choice_options(form, [alpha], ChoiceField.MODE)[:2] == [
        ("default (keep, profile mine)", None),
        ("update [recipe]", RECIPE_OPTION),
    ]
    both = [alpha, vm.state().row(GAMMA)]
    assert presentation.choice_options(form, both, ChoiceField.DEPTH)[0] == (
        "default (the full history, recipe)",
        None,
    )

    assert isinstance(vm.set_to_recipe({ChoiceField.MODE}, ALPHA), Done)
    alpha = vm.state().row(ALPHA)
    assert alpha.checkout is not None and (alpha.checkout.mode, alpha.checkout.ref) == (CheckoutMode.UPDATE, "dev")
    label = presentation.option_label([alpha], ChoiceField.MODE, None)
    assert label == "default (keep, profile mine)"  # below the choice

    vm.set_checkout_ref("v0.0.1", BETA)
    assert isinstance(vm.undo_choices(*CHECKOUTS), Done)
    assert not vm.state().unsaved
    beta = vm.state().row(BETA).checkout
    assert beta is not None and beta.local_path == mine  # the profile's again


def test_defaults_take_a_checkout_out_of_the_profile(tmp_path: Path) -> None:
    """The scenario agreed for F2 (user, 2026-12-07): a profile edits alpha and beta; beta is also one's own checkout
    in the developer's [repos], which is over every profile."""
    session, _ = checkout_session(tmp_path)
    mine = tmp_path / "mine"
    (session.project / LOCAL_FILE).write_text(
        f"[repos.beta]\npath = {str(mine.as_posix())!r}\n"
        "[profiles.mine]\nselect = [{ all = true }]\n"
        '[profiles.mine.repos.alpha]\nref = "dev"\nmode = "keep"\n'
        '[profiles.mine.repos.beta]\nref = "main"\n',
        encoding="utf-8",
    )
    opened = Session.open(session.recipe, session.project, session.workspace).value
    assert opened is not None
    vm = RunViewModel(opened)
    vm.preview("mine")

    def checkout(key: StepKey) -> CheckoutRow:
        found = vm.state().row(key).checkout
        assert found is not None
        return found

    assert (checkout(ALPHA).ref, checkout(ALPHA).mode) == ("dev", CheckoutMode.KEEP)
    assert isinstance(vm.reset_choices(Reset.DEFAULTS, ALPHA), Done)
    assert (checkout(ALPHA).ref, checkout(ALPHA).mode) == ("main", CheckoutMode.UPDATE)  # the recipe's
    assert not presentation.changed(vm.state().row(ALPHA)) and vm.state().unsaved  # mine still names alpha
    assert isinstance(vm.overwrite_profile(), Done) and not vm.state().unsaved
    text = (opened.project / LOCAL_FILE).read_text(encoding="utf-8")
    assert "[profiles.mine.repos.alpha]" not in text and "[profiles.mine.repos.beta]" in text
    assert checkout(ALPHA).ref == "main"  # saved: the profile no longer names it

    assert isinstance(vm.reset_choices(Reset.DEFAULTS, BETA), Done)
    assert checkout(BETA).ref == "dev" and checkout(BETA).local_path == mine  # the recipe's ref; [repos] applies
    assert isinstance(vm.reset_choices(Reset.UNDO, BETA), Done)
    assert checkout(BETA).ref == "main" and not vm.state().unsaved  # in the profile again

    assert isinstance(vm.set_checkout_workspace(True, BETA), Done)
    assert checkout(BETA).local_path is None and vm.choices_form(BETA).workspace  # type: ignore[union-attr]
    assert not vm.state().unsaved  # the session's only: no profile can say it
    vm.set_checkout_depth(1, ALPHA)
    assert isinstance(vm.save_profile("other"), Done)
    text = (opened.project / LOCAL_FILE).read_text(encoding="utf-8")
    assert "[profiles.other.repos.alpha]" in text and "[profiles.other.repos.beta]" in text
    assert text.count("path =") == 1  # [repos.beta]'s: the workspace's folder is not saved
    assert checkout(BETA).local_path is None  # and stays chosen for the session
    assert isinstance(vm.set_checkout_workspace(False, BETA), Done) and checkout(BETA).local_path == mine

    vm.reset_choices(Reset.DEFAULTS, BETA)
    vm.preview("mine")  # another profile than the one edited: nothing taken out of it
    assert checkout(BETA).ref == "main"


def test_a_choice_made_while_the_checkouts_are_read_is_drawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a run the checkouts are read again on its thread (slow on some disks): a ref chosen meanwhile is not
    drawn over by the rows of the choices before it."""
    vm = _vm(tmp_path)
    read = checkouts.checkout_states
    chosen: list[object] = []

    def slow_read(steps: Sequence[Checkout], workspace: Path) -> list[CheckoutState]:
        states = read(steps, workspace)
        if not chosen and len(steps) == len(CHECKOUTS):  # the read after the run: the developer types meanwhile
            chosen.append(vm.set_checkout_ref("v0.0.1", ALPHA))
        return states

    monkeypatch.setattr(view_model, "checkout_states", slow_read)
    assert _finish(vm, vm.run("all")) is RunPhase.SUCCESS
    deadline = time.monotonic() + 30
    while not chosen and time.monotonic() < deadline:  # the read happens after the run's end
        time.sleep(0.01)
    assert isinstance(chosen[0], Done)
    alpha = vm.state().row(ALPHA).checkout
    assert (
        alpha is not None
        and alpha.chosen_ref == "v0.0.1"
        and alpha.view is not None
        and "ref: v0.0.1 (chosen here" in "\n".join(alpha.view.lines())
    )
