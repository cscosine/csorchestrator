"""The TUI driven by Textual's pilot, headless."""

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Checkbox, Input, OptionList, RichLog, Select, SelectionList, Static, Tree

from csorchestrator.application.opening import Opened, open_project
from csorchestrator.application.presentation import NO_PICKS, ProfileAction
from csorchestrator.application.session import Session
from csorchestrator.application.tui import CsorchestratorTui
from csorchestrator.application.tui.app import LIVE, ActionButton, ConfigurationBox, LeaveScreen, VariantBox
from csorchestrator.application.tui.dialogs import ConfirmScreen, NameScreen, PlacesScreen, WorkspaceScreen
from csorchestrator.application.tui.discard import DetailsScreen, DiscardScreen
from csorchestrator.application.tui.profile_editor import ProfileEditorScreen, ToggleBox
from csorchestrator.application.tui.start import StartApp
from csorchestrator.application.view_model import PlaceKind, RunPhase, StepStatus
from csorchestrator.domain.checkout import CheckoutMode
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Skipped, SkipReason
from csorchestrator.domain.profile import StepTarget
from csorchestrator.domain.scope import PerVariant
from csorchestrator.engine.profiles import LOCAL_FILE
from csorchestrator.engine.workspace_link import is_link
from csorchestrator.toolbox import cscmake
from tests.application import shells as builds
from tests.application.shells import (
    ALPHA,
    CHECKOUTS,
    DEBUG,
    GAMMA,
    LONG,
    RELEASE,
    SHELL,
    SLEEP,
    builds_session,
    checkout_session,
    smoke_session,
)
from tests.smoke import smoke_recipe


async def _until(pilot: Pilot[Any], condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        await pilot.pause(0.02)
    await pilot.pause()  # the last changes drawn


def _label(app: CsorchestratorTui, key: StepKey) -> str:
    return str(app._step_nodes[key].label)


def _button(app: CsorchestratorTui, label: str) -> ActionButton:
    return next(b for b in app.query(ActionButton) if str(b.label) == label)


def _selected(app: CsorchestratorTui) -> tuple[StepKey, ...]:
    """The selection, read anew (the UI changes it behind the test's back)."""
    return app.selected


def _log(app: CsorchestratorTui) -> list[str]:
    return [line.text for line in app.query_one("#log", RichLog).lines]


def _details(app: CsorchestratorTui) -> str:
    return app.details_text()


def test_a_highlight_of_the_apps_own_move_is_never_the_users_choice(tmp_path: Path) -> None:
    """Following a run, the cursor moves to each step that starts; its highlight comes later, as a message, maybe
    after the run moved on: it is not taken for the user's choice (the selection and Follow stay)."""

    async def scenario() -> None:
        app = CsorchestratorTui(smoke_session(tmp_path))
        async with app.run_test(size=(160, 50)) as pilot:
            assert app.follow
            for key in (SHELL, RELEASE):  # two steps started before the app handles the first highlight
                with app.vm._lock:
                    app.vm._move_selection(key)
                app._show_selection()
            await pilot.pause()
            assert app.selected == (RELEASE,) and app.follow
            app.query_one(Tree).move_cursor(app._step_nodes[SHELL])  # the user's own choice still counts
            await pilot.pause()
            assert app.selected == (SHELL,) and not app.follow

    asyncio.run(scenario())


def test_the_graph_instead_of_the_tree(tmp_path: Path) -> None:
    """v: the repositories in layers instead of the tree, each line clickable (its steps selected); Only dependencies
    leaves out the lines without one; v again: the tree."""

    async def scenario() -> None:
        app = CsorchestratorTui(smoke_session(tmp_path))
        async with app.run_test(size=(160, 50)) as pilot:
            graph, tree = app.query_one("#graph"), app.query_one("#steps", Tree)
            assert not graph.display and tree.display
            await pilot.press("v")
            assert graph.display and not tree.display
            text = str(app.query_one("#graph-lines", Static).render())
            assert "build  2 steps" in text and "← shell" in text and "sleep" in text
            index = app._graph_keys.index((DEBUG, RELEASE))
            await pilot.click("#graph-lines", offset=(6, index))
            await pilot.pause()
            assert app.selected == (DEBUG, RELEASE) and not app.follow
            app.query_one("#dependencies-only", Checkbox).value = True
            await pilot.pause()
            assert "sleep" not in str(app.query_one("#graph-lines", Static).render())
            await pilot.press("v")
            assert not graph.display and tree.display

    asyncio.run(scenario())


def test_run_follow_select_extra_stop(tmp_path: Path) -> None:
    session = smoke_session(tmp_path)

    async def scenario() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            assert app.selected == (SLEEP,) and "sleep: Sleep a while" in _details(app)  # the first step, at once
            assert _label(app, SHELL).startswith("+ ") and _label(app, DEBUG).startswith("+   debug")
            assert "no run yet" in str(app.query_one("#run-line", Static).render())

            app.query_one("#profile", Select).value = "faults"  # a preview
            await pilot.pause()
            assert _label(app, SHELL).startswith("- ")

            app.query_one("#profile", Select).value = "happy"
            await pilot.click("#run")
            await _until(pilot, lambda: len(_log(app)) >= 2)  # the first step's live output, without a click
            assert app.selected == (SLEEP,) and "status: running" in _details(app)
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.SUCCESS)
            assert app.selected == (RELEASE,)  # followed the run to its last step
            assert "✔ shell" in _label(app, SHELL) and "success" in _label(app, LONG)

            tree = app.query_one(Tree)
            tree.move_cursor(app._step_nodes[LONG])
            await pilot.pause()
            assert app.selected == (LONG,) and not app.follow and len(_log(app)) == 2000

            group = app._step_nodes[DEBUG].parent
            assert group is not None
            tree.move_cursor(group)  # the step id: both variants
            await pilot.pause()
            assert _selected(app) == (DEBUG, RELEASE)
            assert "build [debug]" in _details(app) and "build [release]" in _details(app)
            assert _log(app)[0] == "[debug] line 0" and _log(app)[-1] == "[release] line 4"
            _button(app, "Retry").press()
            await _until(pilot, lambda: app.vm.state().run.profile == "retry" and not app.vm.running)
            assert _selected(app) == (DEBUG, RELEASE)  # the user's selection stays
            assert app.vm.state().row(SHELL).decision is not None and len(_log(app)) == 10

            tree.move_cursor(app._step_nodes[SHELL])
            await pilot.pause()
            _button(app, "clean ⚠").press()
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.click("#yes")
            await _until(pilot, lambda: app.vm.state().run.profile == "extra" and not app.vm.running)
            assert not (session.workspace / smoke_recipe.OUTPUT).exists()

            _button(app, "clean ⚠").press()  # asked again, and refused this time
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, ConfirmScreen)

            await pilot.press("t")  # retry the selected step
            await _until(pilot, lambda: app.vm.state().run.profile == "retry" and not app.vm.running)
            assert (session.workspace / smoke_recipe.OUTPUT).exists()

            await pilot.press("r")  # a run follows again
            await _until(pilot, lambda: app.vm.state().row(SLEEP).status is StepStatus.RUNNING)
            assert app.selected == (SLEEP,) and app.query_one("#stop", Button).disabled is False
            await pilot.press("r")  # refused while running: a notification, nothing else
            await pilot.press("s")
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.INTERRUPTED)
            assert "interrupted" in _label(app, SLEEP)

            tree.move_cursor(app._step_nodes[SHELL])
            await pilot.pause()
            await pilot.press("f")  # follow: nothing is running, the selection stays
            assert app.follow and app.selected == (SHELL,)

            app.query_one("#clean", Select).value = "history"  # the Clean menu
            await pilot.pause()
            assert app.query_one("#clean", Select).is_blank()  # back to its prompt
            await pilot.click("#yes")
            await pilot.pause()
            assert app.vm.state().row(SHELL).last is None
            await pilot.press("q")

    asyncio.run(scenario())


def test_a_past_run_read_only(tmp_path: Path) -> None:
    session = smoke_session(tmp_path)

    async def scenario() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            app.query_one("#profile", Select).value = "happy"
            await pilot.click("#run")
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.SUCCESS)
            happy = app.vm.state().run.run_id
            app.query_one("#profile", Select).value = "faults"
            await pilot.pause()
            await pilot.click("#run")
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.FAILED)

            shown = app.query_one("#shown", Select)
            assert len(app._runs_shown) == 2
            shown.value = happy
            await pilot.pause()
            assert app.vm.state().viewing == happy
            assert "past run, read only" in str(app.query_one("#run-line", Static).render())
            assert app.query_one("#run", Button).disabled and app.query_one("#profile", Select).disabled
            app.query_one(Tree).move_cursor(app._step_nodes[LONG])
            await pilot.pause()
            assert len(_log(app)) == 2000 and all(b.disabled for b in app.query(ActionButton))
            await pilot.press("r")  # refused: read only
            await pilot.pause()
            assert app.vm.state().viewing == happy

            shown.value = LIVE
            await pilot.pause()
            assert app.vm.state().viewing is None and not app.query_one("#run", Button).disabled
            assert app.vm.state().run.profile == "faults"
            await pilot.press("q")

    asyncio.run(scenario())


def test_quit_stops_a_run(tmp_path: Path) -> None:
    session = smoke_session(tmp_path)

    async def scenario() -> CsorchestratorTui:
        app = CsorchestratorTui(session)
        async with app.run_test() as pilot:
            await pilot.press("r")
            await _until(pilot, lambda: app.vm.state().row(SLEEP).status is StepStatus.RUNNING)
            await pilot.press("q")
        return app

    app = asyncio.run(scenario())
    assert app.vm.state().run.phase is RunPhase.INTERRUPTED


def test_a_group_of_checkouts_and_their_modes(tmp_path: Path) -> None:
    session, _ = checkout_session(tmp_path)

    async def scenario() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            node, group = app._groups[ALPHA]
            assert group.keys == CHECKOUTS and str(node.label).startswith("checkout  3 steps")
            assert "on disk: not checked out" in _details(app)  # alpha, the first step

            tree = app.query_one(Tree)
            await pilot.click("#run")
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.SUCCESS)
            assert "3 ✔" in str(node.label)
            tree.move_cursor(app._step_nodes[StepKey("sleep")])
            await pilot.pause()
            assert not app.query_one("#choices").display  # not a checkout

            tree.move_cursor(node)
            await pilot.pause()
            assert _selected(app) == CHECKOUTS and "ref: dev\ndepth: the full history\nmode: update\n" in _details(app)
            assert {str(b.label) for b in app.query(ActionButton)} == {"Retry", "status", "diff", "reset ⚠", "delete ⚠"}

            app.query_one("#step-mode", Select).value = "update"  # for the three
            await _until(pilot, lambda: "mode: update (chosen here)" in _details(app))
            assert {app.vm.state().row(k).checkout.chosen for k in CHECKOUTS} == {CheckoutMode.UPDATE}  # type: ignore[union-attr]

            _button(app, "status").press()
            await _until(pilot, lambda: app.vm.state().run.profile == "extra" and not app.vm.running)
            assert any(line.startswith("[beta] ") for line in _log(app))  # each line names its step

            app.query_one("#step-depth", Select).value = "1"  # the group: all three
            await _until(
                pilot, lambda: "depth: the last commit (chosen here; recipe: the full history)" in _details(app)
            )
            assert not app.query_one("#row-path").display  # one folder, one checkout: not a group
            assert app.query_one("#details-before", Static).display  # the group's title, its rows, then the steps
            tree.move_cursor(app._step_nodes[GAMMA])
            await pilot.pause()
            ref = app.query_one("#step-ref", Input)
            assert app.query_one("#row-path").display and ref.value == ""
            assert "ref" in str(app.query_one("#row-ref .choice-name", Static).render())  # on the row of its value
            ref.value = "main"
            await ref.action_submit()
            await _until(pilot, lambda: "ref: main (chosen here; recipe: v0.0.1)" in _details(app))
            await pilot.click("#choices-defaults")  # no longer edited: the recipe's ref
            await _until(pilot, lambda: "ref: v0.0.1\n" in _details(app))
            assert ref.value == ""  # filled again: nothing chosen here
            every = app.query_one("#every-choice", Select)
            every.value = "undo"  # every checkout: no choice here
            await _until(pilot, lambda: not app.vm.state().unsaved)
            assert every.is_blank()  # a menu: the prompt again
            ref.value = "main"
            await ref.action_submit()
            await _until(pilot, lambda: "ref: main (chosen here; recipe: v0.0.1)" in _details(app))

            await pilot.press("q")  # choices in no profile: asked first
            await pilot.pause()
            assert isinstance(app.screen, LeaveScreen)
            assert [a for a, _ in app.screen.answers] == [ProfileAction.SAVE_AS, ProfileAction.DISCARD]  # all: not own
            await pilot.click("#stay")
            await pilot.pause()
            app.query_one("#profile-menu", Select).value = "save-as"
            await pilot.pause()
            assert isinstance(app.screen, NameScreen)
            name = app.screen.query_one("#name", Input)
            name.value = "mine"
            await name.action_submit()
            await _until(pilot, lambda: app.query_one("#profile", Select).value == "mine")
            assert not app.vm.state().unsaved and "[profiles.mine]" in (app.session.project / LOCAL_FILE).read_text()

            ref.focus()
            ref.value = "dev"  # typed, not applied: marked; leaving the field applies it
            await pilot.pause()
            assert ref.has_class("pending")
            tree.focus()
            await _until(pilot, lambda: app.vm.state().unsaved)
            assert not ref.has_class("pending")
            app.query_one("#profile", Select).value = "all"  # leaving mine: asked first
            await pilot.pause()
            assert isinstance(app.screen, LeaveScreen) and app.screen.answers[0][0] is ProfileAction.SAVE  # own
            await pilot.click("#discard")
            await _until(pilot, lambda: app.vm.state().profile == "all" and not app.vm.state().unsaved)
            await pilot.press("q")  # nothing unsaved: quits

    asyncio.run(scenario())


def test_the_problems_panel(tmp_path: Path) -> None:
    session = smoke_session(tmp_path)

    async def scenario() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            assert app.problems_text() == ""
            app.query_one("#profile", Select).value = "faults"
            await pilot.click("#run")
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.FAILED)
            assert "fault/fail\n  ✘ " in app.problems_text()
            app.query_one("#problem-filter", Select).value = "error"
            await pilot.pause()
            assert "⚠" not in app.problems_text()
            problems = app.query_one("#problems", Tree)
            node = next(n for n in problems.root.children if str(n.label) == "fault/fail")
            problems.select_node(node.children[0])
            await _until(pilot, lambda: app.selected == (StepKey("fault/fail"),))
            assert "status: failed" in _details(app)
            await pilot.press("p")  # into the problems
            assert app.focused is problems
            await pilot.press("p")  # from there: the panel hidden, back to the steps
            assert not app.query_one("#problems-box").display and app.focused is app.query_one("#steps")
            await pilot.press("g")  # the checkouts read again, in the background
            await _until(pilot, lambda: not app.vm._refreshing)

    asyncio.run(scenario())


def test_clean_asks_again_for_the_checkouts_with_local_work(tmp_path: Path) -> None:
    session, _ = checkout_session(tmp_path)

    async def scenario() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.click("#run")
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.SUCCESS)
            beta = session.workspace / "src" / "beta"
            for i in range(250):
                (beta / f"new-{i}.txt").write_text("mine", encoding="utf-8")
            app.query_one("#clean", Select).value = "src"
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen) and app.screen.question.startswith("delete the checkouts")
            assert len(app.screen_stack) == 2  # one question: the menu's return to its prompt is no choice
            app.screen.query_one("#yes", Button).press()
            await _until(pilot, lambda: isinstance(app.screen, DiscardScreen))
            assert app.screen.query_one("#discard", Button).disabled  # nothing ticked: only Keep
            app.screen.query_one("#details-0", Button).press()
            await _until(pilot, lambda: isinstance(app.screen, DetailsScreen))
            assert isinstance(app.screen, DetailsScreen) and "  … and 50 more" in app.screen.lines
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, DiscardScreen)
            app.screen.query_one("#kept-0", Checkbox).value = True
            await pilot.pause()
            assert str(app.screen.query_one("#discard", Button).label) == "Delete the 1 ticked too"
            app.screen.query_one("#discard", Button).press()
            await _until(pilot, lambda: not beta.exists())
            assert not (session.workspace / "src" / "alpha").exists()

    asyncio.run(scenario())


def test_the_configurations_of_a_build(tmp_path: Path) -> None:
    """A toggle per configuration of the selection, before the actions: off, the actions skip it."""
    session = builds_session(tmp_path)

    async def scenario() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            app.query_one(Tree).move_cursor(app._step_nodes[builds.ONE])
            await pilot.pause()
            boxes = {b.configuration.name: b for b in app.query(ConfigurationBox)}
            assert sorted(boxes) == ["debug", "release"] and all(b.value for b in boxes.values())
            boxes["release"].value = False
            await pilot.pause()
            form = app.vm.configurations_form(builds.ONE)
            assert form is not None and form.on == {cscmake.DEBUG}
            _button(app, "say").press()
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.SUCCESS)
            assert [line.text for line in app.vm.log(builds.ONE)] == ["say: debug"]
            app.query_one(Tree).move_cursor(app._step_nodes[builds.PLAIN])
            await pilot.pause()
            assert not list(app.query(ConfigurationBox))

    asyncio.run(scenario())


def test_the_profile_editor(tmp_path: Path) -> None:
    """Profile ▸ New… opens the editor screen on a copy of the current profile; its selection removed (r), two
    lines marked (space) and added (a), a configuration turned off, Save as… names the profile and the main screen
    shows it."""
    session = builds_session(tmp_path)

    async def scenario() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            assert ProfileAction.EDIT not in {str(v) for _, v in app._profile_menu}  # all: the recipe's
            app.query_one("#profile-menu", Select).value = ProfileAction.NEW.value
            await _until(pilot, lambda: isinstance(app.screen, ProfileEditorScreen))
            screen = app.screen
            assert isinstance(screen, ProfileEditorScreen)
            selections = screen.query_one("#selections", OptionList)
            assert "every step" in str(selections.get_option_at_index(0).prompt)
            await pilot.press("r")
            await _until(pilot, lambda: selections.option_count == 0)
            recipe = screen.query_one("#recipe", SelectionList)
            recipe.highlighted = 0
            await pilot.press("space", "down", "space")
            await pilot.pause()
            assert screen.editor.state().left == (StepTarget("one"), StepTarget("two"))
            await pilot.press("a")
            await _until(pilot, lambda: selections.option_count == 2)
            assert not recipe.selected  # the marks cleared
            [paranoid] = [b for b in screen.query(ToggleBox) if str(b.label) == "paranoid"]
            paranoid.value = False
            await _until(pilot, lambda: "release" in str(selections.get_option_at_index(1).prompt))
            screen.query_one("#save-as", Button).press()
            await _until(pilot, lambda: isinstance(app.screen, NameScreen))
            name = app.screen.query_one("#name", Input)
            name.value = "mine"
            await name.action_submit()
            await _until(pilot, lambda: app.query_one("#profile", Select).value == "mine")
            assert not isinstance(app.screen, ProfileEditorScreen)
            assert "run · release" in str(app._step_nodes[builds.TWO].label)

    asyncio.run(scenario())


def test_only_what_runs(tmp_path: Path) -> None:
    """o (or the box) shows only the steps the profile runs; the tree is built again with them."""
    session = builds_session(tmp_path)
    (session.project / LOCAL_FILE).write_text('[profiles.mine]\nselect = [{ step = "one" }]\n', encoding="utf-8")
    opened = Session.open(session.recipe, session.project, session.workspace).value
    assert opened is not None

    async def scenario() -> None:
        app = CsorchestratorTui(opened)
        async with app.run_test(size=(160, 50)) as pilot:
            app.query_one("#profile", Select).value = "mine"
            await _until(pilot, lambda: "run · debug, release" in str(app._step_nodes[builds.ONE].label))
            assert "not in the profile" in str(app._step_nodes[builds.TWO].label)
            await pilot.press("o")
            await _until(pilot, lambda: set(app._step_nodes) == {builds.ONE})
            assert app.query_one("#only-running", Checkbox).value
            await pilot.pause()
            assert app.vm.state().selected == (builds.ONE,)  # the hidden selection moved, not taken back
            assert app.query_one(Tree).cursor_node is app._step_nodes[builds.ONE]
            app.query_one("#only-running", Checkbox).value = False
            await _until(pilot, lambda: builds.TWO in app._step_nodes)

    asyncio.run(scenario())


def test_the_start_screen_and_another_project(tmp_path: Path) -> None:
    """Without a project, the start screen: a script typed and opened; ctrl+o in the main screen asks for another."""
    script = tmp_path / "project" / "smoke_project.py"
    script.parent.mkdir()
    script.write_text(Path(smoke_recipe.__file__).read_text(encoding="utf-8"), encoding="utf-8")

    async def start() -> object:
        app = StartApp()
        async with app.run_test(size=(140, 40)) as pilot:
            assert app.query_one("#open", Button).disabled  # no recent project yet
            field = app.query_one("#script", Input)
            field.value = str(tmp_path / "none.py")
            await field.action_submit()
            await pilot.pause()
            assert "no project script" in str(app.query_one("#problems", Static).render())
            field.value = str(script)
            await field.action_submit()
            await pilot.pause()
        return app.return_value

    opened = asyncio.run(start())
    assert isinstance(opened, Opened) and opened.session.recipe.name == "smoke"

    async def switch() -> object:
        app = CsorchestratorTui(opened.session)
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.press("ctrl+o")
            await pilot.pause()
        return app.return_value

    assert asyncio.run(switch()) is True


def test_the_workspace_moved(tmp_path: Path) -> None:
    """``w``: where the workspace is; a folder typed, the plan asked, the move done; then back in the project."""
    script = tmp_path / "project" / "smoke_project.py"
    script.parent.mkdir()
    script.write_text(Path(smoke_recipe.__file__).read_text(encoding="utf-8"), encoding="utf-8")
    opened = open_project(script=script, workspace=None)
    assert opened.value is not None
    link, big = script.parent / "_csw", tmp_path / "big"

    async def move() -> None:
        app = CsorchestratorTui(opened.value.session)  # type: ignore[union-attr]
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.press("w")
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, WorkspaceScreen) and screen.where == "_csw in the project folder"
            assert screen.query_one("#home", Button).disabled
            field = screen.query_one("#folder", Input)
            field.value = str(big)
            await field.action_submit()
            await pilot.pause()
            question = app.screen
            assert isinstance(question, ConfirmScreen) and question.question.startswith(f"move the workspace {link}")
            await pilot.click("#yes")
            await _until(pilot, lambda: not app.vm.moving and is_link(link))
            await pilot.press("w")
            await pilot.pause()
            assert isinstance(app.screen, WorkspaceScreen) and not app.screen.query_one("#home", Button).disabled
            await pilot.click("#home")
            await pilot.pause()
            await pilot.click("#yes")
            await _until(pilot, lambda: not app.vm.moving and not is_link(link))

    asyncio.run(move())


def test_a_path_copied(tmp_path: Path) -> None:
    """``y``: the folders of the project and of the selected step; the one picked has its path copied."""
    session = builds_session(tmp_path)

    async def copy() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            app.query_one("#steps", Tree).select_node(app._step_nodes[builds.FMT_BUILD.key])
            await _until(pilot, lambda: _selected(app) == (builds.FMT_BUILD.key,))
            await pilot.press("y")
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, PlacesScreen)
            assert [p.kind for p in screen.places][:3] == [PlaceKind.PROJECT, PlaceKind.WORKSPACE, PlaceKind.SOURCES]
            assert screen.query_one("#places", OptionList).option_count == len(screen.places)
            await pilot.press("down", "down", "enter")
            await pilot.pause()
            assert app.clipboard == str(screen.places[2].path) and not isinstance(app.screen, PlacesScreen)
            await pilot.press("y", "escape")
            await pilot.pause()
            assert not isinstance(app.screen, PlacesScreen)

    asyncio.run(copy())


def test_the_variants_of_this_host(tmp_path: Path) -> None:
    """The Variants panel (a) instead of the tree: a toggle per variant, those this host cannot run disabled with why;
    off, the preview skips its steps and the tree no longer draws them."""
    session = builds.variants_session(tmp_path)

    async def scenario() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            await pilot.press("a")
            panel = app.query_one("#variants")
            assert panel.display and not app.query_one(Tree).display and panel.border_title == "Variants 2/3"
            boxes = list(app.query(VariantBox))
            assert [(b.value, b.disabled) for b in boxes] == [(True, False), (True, False), (False, True)]
            lines = [str(s.render()) for s in panel.query(".variant-line")]
            assert lines[0] == "runs · 1 step · 1 run" and lines[2].startswith("another operating system · 1 step")
            gcc, clang = (StepKey("make", PerVariant(v)) for v in (builds.GCC_HERE, builds.CLANG_HERE))
            assert sorted(app._step_nodes, key=str) == sorted([gcc, clang], key=str)  # not the Windows one
            parent = app._step_nodes[gcc].parent
            assert parent is not None and str(parent.label) == "make  2 variants · 2 run"
            assert app.selected == (gcc,) and parent.is_expanded  # the selection opened its step id
            boxes[1].value = False
            await pilot.pause()
            assert app.vm.state().row(clang).decision == Skipped(SkipReason.NOT_CHOSEN)
            assert list(app._step_nodes) == [gcc]  # drawn no longer
            assert panel.border_title == "Variants 1/3"
            assert str(panel.query(".variant-line")[1].render()).startswith("off (for this session)")
            await pilot.press("a")
            assert app.query_one(Tree).display and not panel.display

    asyncio.run(scenario())


def test_the_providers_panel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Providers panel (n) instead of the tree: a line per provider's variant taken that is not exact; chosen,
    back to the tree on its step. A recipe without providers says so."""
    session = builds.providers_session(tmp_path)

    async def scenario() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            await pilot.press("n")
            panel = app.query_one("#providers", Tree)
            assert panel.display and not app.query_one("#steps", Tree).display
            assert panel.border_title == "Providers" and [str(n.label) for n in panel.root.children] == [NO_PICKS]
            await pilot.press("n")
            state = builds.with_pick(app.vm.state())
            monkeypatch.setattr(app.vm, "state", lambda: state)
            await pilot.press("n")
            assert panel.border_title == "Providers [1]"
            (line,) = panel.root.children
            assert str(line.label).endswith(f"{builds.WHY} · {builds.TAKEN} · from the recipe")
            monkeypatch.undo()  # the live state again: the selection follows
            panel.select_node(line)
            await _until(pilot, lambda: app.selected == (builds.PROVIDE_CLANG,))
            assert app.query_one("#steps", Tree).display and not panel.display

    asyncio.run(scenario())


def test_no_providers_panel_without_providers(tmp_path: Path) -> None:
    session = builds.variants_session(tmp_path)

    async def scenario() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            await pilot.press("n")
            assert not app.query_one("#providers", Tree).display and app.query_one("#steps", Tree).display

    asyncio.run(scenario())
