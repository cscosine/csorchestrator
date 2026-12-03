"""The GUI on Qt's offscreen platform: no display needed."""

import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest

# skipped without PySide6, or without the system libraries Qt loads (libEGL on a bare Linux runner)
pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton  # noqa: E402

from csorchestrator.application.gui import MainWindow, run_gui  # noqa: E402
from csorchestrator.application.view_model import RunPhase, StepStatus  # noqa: E402
from csorchestrator.domain.key import StepKey  # noqa: E402
from csorchestrator.domain.scope import PerVariant, Variant  # noqa: E402
from tests.application.shells import LONG, SHELL, SLEEP, smoke_session  # noqa: E402
from tests.smoke import smoke_recipe  # noqa: E402

DEBUG_BUILD = StepKey("build", PerVariant(Variant("debug")))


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
        self.questions: list[str] = []
        self.warnings: list[str] = []
        monkeypatch.setattr(QMessageBox, "question", self._question)
        monkeypatch.setattr(QMessageBox, "warning", self._warning)

    def _question(self, parent: object, title: str, text: str, **kwargs: object) -> QMessageBox.StandardButton:
        self.questions.append(text)
        return QMessageBox.StandardButton.Yes if self.yes else QMessageBox.StandardButton.No

    def _warning(self, parent: object, title: str, text: str) -> QMessageBox.StandardButton:
        self.warnings.append(text)
        return QMessageBox.StandardButton.Ok


def test_run_select_extra_stop(qt: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answers = Answers(monkeypatch)
    session = smoke_session(tmp_path)
    window = MainWindow(session)
    window.show()
    assert window._items[SHELL].text(0) == "+   shell" and window._items[DEBUG_BUILD].text(0) == "+   variant debug"
    assert "no run yet" in window.run_line.text() and not window.stop_button.isEnabled()

    window.profile.setCurrentText("faults")  # a preview
    qt.processEvents()
    assert window._items[SHELL].text(0).startswith("- ")
    window.profile.setCurrentText("happy")
    window.run_button.click()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.SUCCESS)
    assert window._items[SHELL].text(0) == "+ ✔ shell" and window._items[SHELL].text(1) == "success"
    assert window._items[LONG].text(2).endswith("s") and window.run_button.isEnabled()

    window.tree.setCurrentItem(window._items[LONG])
    assert window.selected == LONG and window.log.document().blockCount() == 2000
    assert window.log.document().firstBlock().text() == "line 0"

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

    window.run_button.click()
    _until(qt, lambda: window.vm.state().row(SLEEP).status is StepStatus.RUNNING)
    assert window.stop_button.isEnabled() and not window.run_button.isEnabled()
    assert not window.profile.isEnabled()
    window.stop_button.click()
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.INTERRUPTED)
    assert window._items[SLEEP].text(1) == "interrupted"

    answers.yes = True
    window.clean_button.click()
    qt.processEvents()
    assert window.vm.state().row(SHELL).last is None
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
