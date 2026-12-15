"""The GUI on Qt's offscreen platform: no display needed."""

import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest

# Qt needs its system libraries even offscreen (libEGL on Linux: CI installs them)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTreeWidgetItem,
    QWidget,
)

from csorchestrator.application import presentation, view_model  # noqa: E402
from csorchestrator.application.gui import MainWindow, icon, run_gui  # noqa: E402
from csorchestrator.application.gui.discard import DiscardDialog  # noqa: E402
from csorchestrator.application.gui.profile_editor import ProfileEditorDialog  # noqa: E402
from csorchestrator.application.gui.start import StartDialog  # noqa: E402
from csorchestrator.application.gui.window import _children  # noqa: E402
from csorchestrator.application.opening import open_project  # noqa: E402
from csorchestrator.application.presentation import ProfileAction  # noqa: E402
from csorchestrator.application.session import Session  # noqa: E402
from csorchestrator.application.view_model import RunPhase, StepStatus  # noqa: E402
from csorchestrator.domain.checkout import CheckoutMode  # noqa: E402
from csorchestrator.domain.key import StepKey  # noqa: E402
from csorchestrator.domain.plan import Skipped, SkipReason  # noqa: E402
from csorchestrator.domain.scope import PerVariant  # noqa: E402
from csorchestrator.engine.clean import Kept  # noqa: E402
from csorchestrator.engine.profiles import LOCAL_FILE  # noqa: E402
from csorchestrator.engine.workspace_link import is_link  # noqa: E402
from csorchestrator.toolbox import cscmake  # noqa: E402
from csorchestrator.toolbox.opener import Launch, Tool  # noqa: E402
from tests.application import shells as builds  # noqa: E402
from tests.application.shells import (  # noqa: E402
    ALPHA,
    CHECKOUTS,
    DEBUG,
    GAMMA,
    LONG,
    RELEASE,
    SHELL,
    SLEEP,
    builds_session,  # noqa: E402
    checkout_session,
    smoke_session,
)
from tests.smoke import smoke_recipe  # noqa: E402


@pytest.fixture(scope="module")
def qt() -> QApplication:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    return app


def _until(qt: QApplication, condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        qt.processEvents()
        time.sleep(0.01)
    for _ in range(3):  # the last changes drawn
        qt.processEvents()


def _button(window: MainWindow, text: str) -> QPushButton:
    return next(b for b in window.findChildren(QPushButton) if b.text() == text)


class Answers:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.yes = True
        self.leave: str | None = "discard"  # the answer to the choices not saved, on leaving a profile or closing
        self.questions: list[str] = []
        self.warnings: list[str] = []
        monkeypatch.setattr(QMessageBox, "question", self._question)
        monkeypatch.setattr(QMessageBox, "warning", self._warning)
        monkeypatch.setattr(MainWindow, "ask_leave", self._leave)

    def _leave(self, question: str, answers: object) -> str | None:  # set on the class, called unbound: no window
        self.questions.append(question)
        return self.leave

    def _question(
        self, parent: object, title: str, text: str, *args: object, **kwargs: object
    ) -> QMessageBox.StandardButton:
        self.questions.append(text)
        return QMessageBox.StandardButton.Yes if self.yes else QMessageBox.StandardButton.No

    def _warning(self, parent: object, title: str, text: str) -> QMessageBox.StandardButton:
        self.warnings.append(text)
        return QMessageBox.StandardButton.Ok


def _selected(window: MainWindow) -> tuple[StepKey, ...]:
    """The selection, read anew (the UI changes it behind the test's back)."""
    return window.selected


def _log(window: MainWindow) -> list[str]:
    return window.log.toPlainText().splitlines()


def test_run_follow_select_extra_stop(qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answers = Answers(monkeypatch)
    session = smoke_session(tmp_path)
    window = MainWindow(session)
    window.show()
    assert window.selected == (SLEEP,) and window.details_text().startswith("sleep: Sleep a while")
    assert window._items[SHELL].text(0) == "+   shell" and window._items[DEBUG].text(0) == "+   debug"
    assert "no run yet" in window.run_line.text() and not window.stop_button.isEnabled()

    window.profile.setCurrentText("faults")  # a preview
    qt.processEvents()
    assert window._items[SHELL].text(0).startswith("- ")
    window.profile.setCurrentText("happy")
    window.run_button.click()
    _until(qt, lambda: len(_log(window)) >= 2)  # the first step's live output, without a click
    assert window.selected == (SLEEP,) and "status: running" in window.details_text()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.SUCCESS)
    assert window.selected == (RELEASE,)  # followed the run to its last step
    shell = window._items[SHELL]
    assert shell.text(0) == "+ ✔ shell" and shell.text(1) == "run" and shell.text(2) == "success"
    assert window._items[LONG].text(3).endswith("s") and window.run_button.isEnabled()

    window.tree.setCurrentItem(window._items[LONG])
    assert window.selected == (LONG,) and not window.follow_button.isChecked()
    assert window.log.document().blockCount() == 2000 and _log(window)[0] == "line 0"

    group = window._items[DEBUG].parent()
    assert group is not None
    window.tree.setCurrentItem(group)  # the step id: both variants
    assert _selected(window) == (DEBUG, RELEASE)
    assert "build [debug]" in window.details_text() and "build [release]" in window.details_text()
    assert _log(window)[0] == "[debug] line 0" and _log(window)[-1] == "[release] line 4"
    _button(window, "Retry").click()
    _until(qt, lambda: window.vm.state().run.profile == "retry" and not window.vm.running)
    assert _selected(window) == (DEBUG, RELEASE) and len(_log(window)) == 10  # the user's selection stays

    window.tree.setCurrentItem(window._items[SHELL])
    _button(window, "clean ⚠").click()
    _until(qt, lambda: not window.vm.running)
    assert answers.questions == ["destructive: shell (clean). Go on?"]
    assert not (session.workspace / smoke_recipe.OUTPUT).exists()
    answers.yes = False
    _button(window, "clean ⚠").click()
    assert len(answers.questions) == 2 and window.vm.state().run.profile == "extra"

    _button(window, "Retry").click()
    _until(qt, lambda: window.vm.state().run.profile == "retry" and not window.vm.running)
    assert (session.workspace / smoke_recipe.OUTPUT).exists()
    window._extra("dance")  # refused: a warning
    assert answers.warnings and "has no action 'dance'" in answers.warnings[0]

    window.run_button.click()  # a run follows again
    _until(qt, lambda: window.vm.state().row(SLEEP).status is StepStatus.RUNNING)
    assert window.selected == (SLEEP,) and window.follow_button.isChecked()
    assert window.stop_button.isEnabled() and not window.run_button.isEnabled()
    assert not window.profile.isEnabled()
    window.tree.setCurrentItem(window._items[SHELL])
    window.follow_button.setChecked(True)  # follow again: back to the running step
    assert window.selected == (SLEEP,)
    window.stop_button.click()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.INTERRUPTED)
    assert window._items[SLEEP].text(2) == "interrupted"

    answers.yes = True
    window.clean_actions["history"].trigger()
    qt.processEvents()
    assert window.vm.state().row(SHELL).last is None
    window.close()


def test_the_graph_beside_the_tree(qt: QApplication, tmp_path: Path) -> None:
    """A box per repository (a step alone: its own), an arrow per dependency; the boxes drawn as the steps run; a
    click on one selects its steps; Only dependencies leaves out the boxes without arrows."""
    window = MainWindow(smoke_session(tmp_path))
    window.show()
    window.steps_tabs.setCurrentIndex(1)
    boxes = window.graph.boxes
    assert set(boxes) == set(window.vm.state().graph.nodes) and "smokeA" in boxes and "build/smokeA" not in boxes
    assert boxes["build"].rect().left() > boxes["shell"].rect().right()  # a layer to the right of what it needs
    assert boxes["sleep"].pen().widthF() == 3.0  # the selection outlined
    window.profile.setCurrentText("happy")
    window.run_button.click()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.SUCCESS)
    _until(qt, lambda: "2 ✔" in window.graph._statuses["build"].text())
    for name, keys in (("shell", (SHELL,)), ("build", (DEBUG, RELEASE))):
        window.graph.viewport().update()
        point = window.graph.mapFromScene(boxes[name].rect().center())
        QTest.mouseClick(window.graph.viewport(), Qt.MouseButton.LeftButton, pos=point)
        assert window.selected == keys and not window.vm.state().follow
    assert boxes["build"].pen().widthF() == 3.0 and boxes["shell"].pen().widthF() == 1.0
    window.dependencies_only.setChecked(True)
    qt.processEvents()
    assert "sleep" not in window.graph.boxes and "build" in window.graph.boxes
    window.close()


def test_a_past_run_read_only(qt: QApplication, tmp_path: Path) -> None:
    window = MainWindow(smoke_session(tmp_path))
    window.profile.setCurrentText("happy")
    window.run_button.click()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.SUCCESS)
    happy = window.vm.state().run.run_id
    window.profile.setCurrentText("faults")
    window.run_button.click()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.FAILED)

    assert window.shown.count() == 3
    window.shown.setCurrentIndex(window.shown.findData(happy))
    qt.processEvents()
    assert window.vm.state().viewing == happy and window.run_line.text().startswith("past run, read only")
    assert not window.run_button.isEnabled() and not window.profile.isEnabled()
    window.tree.setCurrentItem(window._items[LONG])
    assert window.log.document().blockCount() == 2000 and not _button(window, "Retry").isEnabled()

    window.shown.setCurrentIndex(0)
    qt.processEvents()
    assert window.vm.state().viewing is None and window.run_button.isEnabled()
    assert window.vm.state().run.profile == "faults"
    window.close()


def test_the_report_of_the_run_shown(qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    window = MainWindow(smoke_session(tmp_path))
    answers = Answers(monkeypatch)
    assert not window.report_button.isEnabled() and not window.report_menu.isEnabled()
    file_menu = window.menuBar().actions()[0].menu()
    assert isinstance(file_menu, QMenu) and window.report_menu.menuAction() in file_menu.actions()
    window._copy_report()
    assert len(answers.warnings) == 1
    window.profile.setCurrentText("happy")
    window.run_button.click()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.SUCCESS)
    assert window.report_button.isEnabled() and window.report_menu.isEnabled()
    window.copy_report.trigger()
    assert QApplication.clipboard().text().startswith("# smoke: succeeded\n")

    proposed: list[Path] = []
    file: Path | None = None

    def ask(self: MainWindow, path: Path) -> Path | None:
        proposed.append(path)
        return file

    monkeypatch.setattr(MainWindow, "ask_report_file", ask)
    window.save_report.trigger()  # cancelled
    file = tmp_path / "run.md"
    window.save_report.trigger()
    assert proposed[0].name == f"smoke-{window.vm.state().run.run_id}.md"
    assert file.read_text(encoding="utf-8") == QApplication.clipboard().text()
    window.close()


def test_closing_stops_a_run(qt: QApplication, tmp_path: Path) -> None:
    window = MainWindow(smoke_session(tmp_path))
    window.run_button.click()
    _until(qt, lambda: window.vm.state().row(SLEEP).status is StepStatus.RUNNING)
    window.close()
    assert window.vm.state().run.phase is RunPhase.INTERRUPTED


def test_run_gui(qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(QApplication, "exec", lambda self: 0)
    assert run_gui(smoke_session(tmp_path)) == 0
    assert not QApplication.windowIcon().isNull()


def test_the_icon_has_a_file_per_size(qt: QApplication) -> None:
    for size in icon.SIZES:
        image = QImage(str(icon.ICONS / f"{size}.png"))
        assert (image.width(), image.height()) == (size, size)
    assert {s.width() for s in icon.app_icon().availableSizes()} == set(icon.SIZES)
    assert not StartDialog().icon.pixmap().isNull()


def test_the_start_dialog_and_the_file_menu(qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a project, the start dialog; a script opened there; File ▸ Open recent replaces the window."""
    script = tmp_path / "project" / "smoke_project.py"
    script.parent.mkdir()
    script.write_text(Path(smoke_recipe.__file__).read_text(encoding="utf-8"), encoding="utf-8")
    dialog = StartDialog()
    assert not dialog.open_button.isEnabled()  # no recent project yet
    monkeypatch.setattr(dialog, "ask_script", lambda: tmp_path / "none.py")
    dialog._open_script()
    assert "no project script" in dialog.problems.text() and dialog.opened is None
    monkeypatch.setattr(dialog, "ask_script", lambda: script)
    dialog._open_script()
    assert dialog.result() == QDialog.DialogCode.Accepted and dialog.opened is not None
    window = MainWindow(dialog.opened.session)
    window.show()
    window._draw_recent_menu()
    [entry] = window.recent_menu.actions()
    assert entry.text().startswith("project  ") and entry.isEnabled()
    entry.trigger()
    _until(qt, lambda: not window.isVisible())
    assert window.successor.isVisible() and window.successor.session.recipe.name == "smoke"
    window.successor.close()


def test_the_workspace_moved(qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """File ▸ Workspace: where it is; moved to a folder picked (asked first, done on a thread), then back."""
    answers = Answers(monkeypatch)
    script = tmp_path / "project" / "smoke_project.py"
    script.parent.mkdir()
    script.write_text(Path(smoke_recipe.__file__).read_text(encoding="utf-8"), encoding="utf-8")
    opened = open_project(script=script, workspace=None)
    assert opened.value is not None
    window = MainWindow(opened.value.session)
    window._draw_workspace_menu()
    assert window.workspace_where.text() == "_csw in the project folder" and not window.home_action.isEnabled()
    big = tmp_path / "big"
    monkeypatch.setattr(window, "ask_workspace_folder", lambda: big)
    window.move_action.trigger()
    assert answers.questions[-1].startswith(f"move the workspace {script.parent / '_csw'} to {big}")
    _until(qt, lambda: not window.vm.moving and is_link(script.parent / "_csw"))
    window._draw_workspace_menu()
    place = window.vm.workspace_place()
    assert place is not None and place.real == big.resolve() and window.home_action.isEnabled()
    assert (
        window.workspace_where.text() == presentation.workspace_where(place, place.link) != "_csw in the project folder"
    )
    window.home_action.trigger()
    _until(qt, lambda: not window.vm.moving and not is_link(script.parent / "_csw"))
    window.close()


def test_a_group_of_checkouts_and_their_modes(
    qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = Answers(monkeypatch)
    session, _ = checkout_session(tmp_path)
    window = MainWindow(session)
    item, group = window._groups[ALPHA]
    assert group.keys == CHECKOUTS and item.text(0) == "checkout  3 steps · 3 run"
    assert "on disk: not checked out" in window.details_text()

    window.run_button.click()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.SUCCESS)
    assert item.text(0) == "checkout  3 steps · 3 run  3 ✔"
    window.tree.setCurrentItem(window._items[StepKey("sleep")])
    qt.processEvents()
    assert window.choices.isHidden()  # not a checkout

    window.tree.setCurrentItem(item)
    qt.processEvents()
    assert (
        _selected(window) == CHECKOUTS and "ref: dev\ndepth: the full history\nmode: update\n" in window.details_text()
    )
    assert {"Retry", "status", "diff", "reset ⚠", "delete ⚠"} <= {b.text() for b in window.findChildren(QPushButton)}

    box = window.findChild(QComboBox, "step-mode")
    assert isinstance(box, QComboBox)
    box.setCurrentIndex(box.findData(CheckoutMode.UPDATE))  # for the three
    _until(qt, lambda: "mode: update (chosen here)" in window.details_text())
    assert {window.vm.state().row(k).checkout.chosen for k in CHECKOUTS} == {CheckoutMode.UPDATE}  # type: ignore[union-attr]

    _button(window, "status").click()
    _until(qt, lambda: window.vm.state().run.profile == "extra" and not window.vm.running)
    assert any(line.startswith("[beta] ") for line in _log(window))

    window.step_depth.setCurrentIndex(window.step_depth.findData(1))  # the group: all three
    _until(qt, lambda: "depth: the last commit (chosen here; recipe: the full history)" in window.details_text())
    assert not window.choices.isHidden() and window.step_path.isHidden()  # one folder, one checkout: not a group
    shared = window.details.topLevelItem(0)
    assert shared is not None and shared.text(0) == "the 3 selected checkouts"  # the group's choices, on top
    assert [_editor(window, shared.child(i)) for i in range(shared.childCount())] == [
        window.step_ref,
        window.step_depth,
        window.step_mode,
    ]
    window.tree.setCurrentItem(window._items[GAMMA])
    qt.processEvents()
    assert not window.step_path.isHidden()
    # the tags as the checkouts are read after the run (slower than the run's end on some runners)
    _until(qt, lambda: "v0.0.1" in window.step_ref.completer().model().stringList())  # type: ignore[attr-defined]
    holder = window.step_ref.parentWidget()  # one checkout: each choice on the row of its value
    (checkout,) = [s for s in _children(window.details.topLevelItem(0)) if s.text(0) == "checkout"]  # type: ignore[arg-type]
    rows = {r.text(0): r for r in _children(checkout)}
    assert _editor(window, rows["ref"]) is window.step_ref and _editor(window, rows["mode"]) is window.step_mode
    assert _editor(window, rows["folder"]) is window.path_editor
    window.step_ref.setText("main")
    window.step_ref.editingFinished.emit()
    _until(qt, lambda: "ref: main (chosen here; recipe: v0.0.1)" in window.details_text())
    assert window.step_ref.parentWidget() is holder  # drawn again in place: the editor never left its row
    assert window.step_mode.itemText(0) == "default (update, recipe)"
    assert window.step_mode.itemText(1) == "update [recipe]"
    window.reset_buttons[0].click()  # undo here: gamma's ref
    _until(qt, lambda: "ref: v0.0.1\n" in window.details_text())
    assert window.step_ref.text() == ""  # filled again
    window.step_ref.setText("main")
    window.step_ref.editingFinished.emit()
    _until(qt, lambda: "ref: main (chosen here; recipe: v0.0.1)" in window.details_text())

    answers.leave = None
    assert not window.close()  # stayed
    assert answers.questions[-1].startswith("The choices made here are not saved in profile all. all is not")
    window.profile.setCurrentText("happy" if window.profile.findText("happy") >= 0 else "all")
    monkeypatch.setattr(window, "ask_profile_name", lambda prompt: "mine")
    actions = window.profile_actions
    actions[ProfileAction.SAVE_AS].trigger()
    _until(qt, lambda: window.profile.currentText() == "mine")
    assert not actions[ProfileAction.DISCARD].isEnabled() and actions[ProfileAction.RENAME].isEnabled()
    assert not window.vm.state().unsaved and "[profiles.mine]" in (session.project / LOCAL_FILE).read_text()
    asked = len(answers.questions)
    assert window.close()
    assert len(answers.questions) == asked  # nothing unsaved: not asked


def test_the_problems_panel(qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Answers(monkeypatch)
    window = MainWindow(smoke_session(tmp_path))
    window.show()
    assert window.problems_text() == "" and window.problem_count.text() == "no problems"
    window.profile.setCurrentText("faults")
    window.run_button.click()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.FAILED)
    text = window.problems_text()
    assert "fault/fail\n  ✘ " in text and "error" in window.problem_count.text()
    window.problem_filter.setCurrentIndex(window.problem_filter.count() - 1)  # errors only
    assert "⚠" not in window.problems_text()
    (fail,) = window.problems.findItems("fault/fail", Qt.MatchFlag.MatchExactly)
    window.problems.itemClicked.emit(fail.child(0), 0)
    assert window.selected == (StepKey("fault/fail"),) and "status: failed" in window.details_text()


def test_clean_asks_again_for_the_checkouts_with_local_work(
    qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = Answers(monkeypatch)
    session, _ = checkout_session(tmp_path)
    window = MainWindow(session)
    window.run_button.click()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.SUCCESS)
    beta = session.workspace / "src" / "beta"
    for i in range(250):
        (beta / f"new-{i}.txt").write_text("mine", encoding="utf-8")
    asked: list[tuple[Path, ...]] = []

    def ask(workspace: Path, kept: tuple[Kept, ...]) -> tuple[Path, ...] | None:
        asked.append(tuple(k.path for k in kept))
        dialog = DiscardDialog(workspace, kept, window)
        assert not dialog.discard.isEnabled() and dialog.keep.isDefault()  # nothing ticked: only Keep
        details = dialog.show_details(kept[0])
        assert "  … and 50 more" in details.findChild(QPlainTextEdit).toPlainText()  # type: ignore[union-attr]
        details.close()
        dialog.boxes[0].setChecked(True)
        assert dialog.discard.isEnabled() and dialog.discard.text() == "Delete the 1 ticked too"
        dialog.discard.click()
        return dialog.ticked()

    monkeypatch.setattr(window, "ask_discard", ask)
    window.clean_actions["src"].trigger()
    _until(qt, lambda: not beta.exists())
    assert asked == [(Path("src/beta"),)] and answers.questions[-1].startswith("delete the checkouts")
    window.close()


def _editor(window: MainWindow, item: QTreeWidgetItem | None) -> QWidget | None:
    """The choice editor in a details row's value cell."""
    holder = window.details.itemWidget(item, 1) if item is not None else None
    found = [w for w in window._editors.values() if holder is not None and w.parentWidget() is holder]
    return found[0] if found else None


def test_the_configurations_of_a_build(qt: QApplication, tmp_path: Path) -> None:
    """A toggle per configuration of the selection, before the actions: off, the actions skip it."""
    window = MainWindow(builds_session(tmp_path))
    window.show()
    window.tree.setCurrentItem(window._items[builds.ONE])
    qt.processEvents()
    boxes = {b.text(): b for b in window.findChildren(QCheckBox) if b.objectName().startswith("configuration-")}
    assert sorted(boxes) == ["debug", "release"] and all(b.isChecked() for b in boxes.values())
    boxes["release"].setChecked(False)
    form = window.vm.configurations_form(builds.ONE)
    assert form is not None and form.on == {cscmake.DEBUG}
    say = next(b for b in window.findChildren(QPushButton) if b.text() == "say")
    say.click()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.SUCCESS)
    assert [line.text for line in window.vm.log(builds.ONE)] == ["say: debug"]
    window.tree.setCurrentItem(window._items[builds.PLAIN])
    qt.processEvents()
    assert not [b for b in window.findChildren(QCheckBox) if b.objectName().startswith("configuration-")]
    window.close()


def test_the_profile_editor(qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Profile ▸ New… opens the editor on a copy of the current profile; two steps picked at once and added, a
    configuration turned off, Save as… names the profile and the main window shows it. A pick keeps the scroll."""
    window = MainWindow(builds_session(tmp_path))
    window.show()
    qt.processEvents()
    assert not window.profile_actions[ProfileAction.EDIT].isEnabled()  # all: the recipe's
    dialogs: list[ProfileEditorDialog] = []
    monkeypatch.setattr(window, "run_editor", dialogs.append)
    window.profile_actions[ProfileAction.NEW].trigger()
    [dialog] = dialogs
    dialog.resize(600, 200)  # the recipe scrolls
    dialog.show()
    qt.processEvents()
    assert dialog.selections.item(0).text() == "every step · default action"
    assert dialog.selections.count() > 1  # the lines it runs, under it
    bar = dialog.recipe.verticalScrollBar()
    bar.setValue(bar.maximum())
    last = dialog.recipe.item(dialog.recipe.count() - 1)
    last.setSelected(True)
    qt.processEvents()
    assert bar.value() == bar.maximum() and last.isSelected()  # drawn in place: no jump
    last.setSelected(False)
    dialog.remove_button.click()
    assert dialog.selections.count() == 0
    width = dialog.width()
    dialog.recipe.selectAll()  # every line at once: counted in the status, the window as wide as before
    dialog.add_button.click()
    qt.processEvents()
    assert dialog.status.text().endswith("selections added") and dialog.width() == width
    while dialog.selections.count():
        dialog.remove_button.click()
    texts = [dialog.recipe.item(i).text() for i in range(dialog.recipe.count())]
    assert texts[:2] == ["○ one", "○ two"]
    dialog.recipe.item(0).setSelected(True)
    dialog.recipe.item(1).setSelected(True)
    dialog.add_button.click()
    assert [dialog.selections.item(i).text() for i in range(dialog.selections.count())] == [
        "one · default action",
        "two · default action",
    ]
    assert dialog.selections.currentRow() == 1 and not dialog.recipe.selectedItems()
    [paranoid] = [b for b in dialog.boxes if b.text() == "paranoid"]
    paranoid.setChecked(False)
    assert dialog.selections.item(1).text() == "two · default action · release"
    monkeypatch.setattr(dialog, "ask_name", lambda prompt: "mine")
    dialog.save_as_button.click()
    assert dialog.result() == QDialog.DialogCode.Accepted
    _until(qt, lambda: window.profile.currentText() == "mine")
    assert window._items[builds.TWO].text(1) == "run · release"
    assert window.profile_actions[ProfileAction.EDIT].isEnabled()
    window.close()


def test_only_what_runs(qt: QApplication, tmp_path: Path) -> None:
    """The runs column says what runs; Only what runs hides the rest (a step id or a group without any, too)."""
    project = tmp_path / "project"
    project.mkdir()
    (project / LOCAL_FILE).write_text('[profiles.mine]\nselect = [{ step = "one" }]\n', encoding="utf-8")
    session = Session.open(builds.BUILDS_RECIPE, project, tmp_path / "workspace").value
    assert session is not None
    window = MainWindow(session)
    window.show()
    window.vm.preview("mine")
    qt.processEvents()
    _until(qt, lambda: window._items[builds.ONE].text(1) == "run · debug, release")
    assert window._items[builds.TWO].text(1) == "not in the profile"
    window.only_running_button.click()
    _until(qt, lambda: window._items[builds.TWO].isHidden())
    twice = window._items[builds.TWICE_GCC].parent()  # the step id over its variants
    assert twice is not None and twice.isHidden() and not window._items[builds.ONE].isHidden()
    window.only_running_button.click()
    _until(qt, lambda: not window._items[builds.TWO].isHidden())
    window.close()


def _files_only(tool: Tool, folder: Path, **_: object) -> Launch | None:
    """Only a file manager on this "host"."""
    return Launch(("files", str(folder)), folder) if tool is Tool.FOLDER else None


def test_the_folders_opened(qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """File ▸ Open a folder: the project and the workspace; a step's Open ▾: its folders, each in the tools found
    (started, never waited for) or its path copied."""
    answers = Answers(monkeypatch)
    window = MainWindow(builds_session(tmp_path))
    started: list[tuple[str, ...]] = []
    monkeypatch.setattr(window.vm, "_start_program", lambda command, cwd, env: started.append(tuple(command)))
    monkeypatch.setattr(  # only a file manager on this "host"
        view_model,
        "launch_for",
        lambda tool, folder, **_: Launch(("files", str(folder)), folder) if tool is Tool.FOLDER else None,
    )
    window.show()
    window._draw_folders_menu()
    assert [a.text() for a in window.folders_menu.actions()] == [
        presentation.place_line(p) for p in window.vm.project_places()
    ]
    key = builds.FMT_BUILD.key
    sources = window.vm.places(key)[0]
    sources.path.mkdir(parents=True)
    window.tree.setCurrentItem(window._items[key])
    qt.processEvents()
    button = window.open_button
    assert button is not None and button.menu() is not None
    menus = {a.text(): a.menu() for a in button.menu().actions()}
    assert list(menus) == [presentation.place_line(p) for p in window.vm.places(key)]
    menu = menus[presentation.place_line(window.vm.places(key)[0])]
    assert isinstance(menu, QMenu)
    of_sources = {a.text(): a for a in menu.actions()}
    assert list(of_sources) == [presentation.TOOL_LABELS[Tool.FOLDER], presentation.COPY_PATH]
    of_sources[presentation.COPY_PATH].trigger()
    assert QApplication.clipboard().text() == str(sources.path)
    of_sources[presentation.TOOL_LABELS[Tool.FOLDER]].trigger()
    assert started == [("files", str(sources.path))] and not answers.warnings
    window.tree.setCurrentItem(window._items[builds.ONE])
    qt.processEvents()
    assert window.open_button is None  # a step with no folders: no Open
    window.close()


def test_the_variants_of_this_host(qt: QApplication, tmp_path: Path) -> None:
    """The Variants tab: a check box per variant that runs here, the others greyed with why; off, the preview skips
    its steps and the tree no longer draws them."""
    window = MainWindow(builds.variants_session(tmp_path))
    window.show()
    qt.processEvents()
    table = window.variants_table
    assert table is not None and window.steps_tabs.tabText(2) == "Variants 2/3"
    items = [table.topLevelItem(i) for i in range(table.topLevelItemCount())]
    assert [i.text(2) for i in items if i is not None] == ["runs", "runs", "another operating system"]
    assert items[2] is not None and not items[2].flags() & Qt.ItemFlag.ItemIsUserCheckable
    assert items[0] is not None and items[0].text(1) == "1 step · 1 run"
    gcc, clang, windows = (
        StepKey("make", PerVariant(v)) for v in (builds.GCC_HERE, builds.CLANG_HERE, builds.ON_WINDOWS)
    )
    assert window._items[windows].isHidden() and not window._items[clang].isHidden()
    parent = window._items[gcc].parent()
    assert (
        parent is not None and parent.text(0) == "make  2 variants · 2 run" and parent.isExpanded()
    )  # the selection opened it
    clang_item = items[1]
    assert clang_item is not None
    clang_item.setCheckState(0, Qt.CheckState.Unchecked)
    qt.processEvents()
    assert window.vm.state().row(clang).decision == Skipped(SkipReason.NOT_CHOSEN)
    assert window._items[clang].isHidden() and window.steps_tabs.tabText(2) == "Variants 1/3"
    assert clang_item.text(2) == "off (for this session)"
    window.close()


def test_the_providers_tab(qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only with providers: a row per provider's variant taken that is not exact; a click selects its step."""
    plain = MainWindow(builds.variants_session(tmp_path))
    assert plain.providers_table is None
    plain.close()
    window = MainWindow(builds.providers_session(tmp_path / "p"))
    window.show()
    qt.processEvents()
    table = window.providers_table
    assert table is not None and table.topLevelItemCount() == 0
    index = window.steps_tabs.indexOf(table)
    assert window.steps_tabs.tabText(index) == "Providers"
    state = builds.with_pick(window.vm.state())
    monkeypatch.setattr(window.vm, "state", lambda: state)
    window._draw_providers()
    item = table.topLevelItem(0)
    assert item is not None and item.text(1) == builds.WHY and item.text(2) == builds.TAKEN
    assert window.steps_tabs.tabText(index) == "Providers [1]"
    window.steps_tabs.setCurrentWidget(table)
    window._pick_clicked(item, 0)
    assert window.tree.currentItem() is window._items[builds.PROVIDE_CLANG]
    assert window.steps_tabs.currentWidget() is window.tree
    window.close()
