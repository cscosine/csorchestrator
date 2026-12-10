"""The GUI used as a developer does (S2h): by the mouse and the keyboard on the widgets' places, at 1280×720 and
1920×1080, on the smoke recipe and on a recipe as large as tpbl's. Checked at each step: the window keeps its size,
no button's text is cut, an interaction is drawn at once; a screenshot of each step to review."""

import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6", reason="the [gui] extra")

from PySide6.QtCore import QSize, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton, QWidget  # noqa: E402

from csorchestrator.application.gui import MainWindow  # noqa: E402
from csorchestrator.application.gui.profile_editor import ProfileEditorDialog  # noqa: E402
from csorchestrator.application.profile_editor import ProfileEditor  # noqa: E402
from csorchestrator.application.view_model import RunPhase  # noqa: E402
from csorchestrator.domain.key import StepKey  # noqa: E402
from csorchestrator.domain.scope import PerVariant  # noqa: E402
from tests.application.shells import SHELL, smoke_session  # noqa: E402
from tests.usability.large_recipe import VARIANTS, large_session  # noqa: E402

pytestmark = pytest.mark.usability

SIZES = ((1280, 720), (1920, 1080))
AT_ONCE = 0.1
"""Seconds: an interaction drawn within this (plan S2h)."""
FMT_EIGEN = StepKey("build/fmt-eigen", PerVariant(VARIANTS[2]))


@pytest.fixture(scope="module")
def qt() -> QApplication:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    return app


def _until(qt: QApplication, condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        qt.processEvents()
        time.sleep(0.01)
    for _ in range(3):
        qt.processEvents()


def _timed(qt: QApplication, act: Callable[[], None]) -> float:
    start = time.monotonic()
    act()
    qt.processEvents()
    return time.monotonic() - start


def _cut(widget: QWidget) -> list[str]:
    """The visible buttons whose text does not fit."""
    return [
        b.text()
        for b in widget.findChildren(QPushButton)
        if b.isVisible() and b.fontMetrics().horizontalAdvance(b.text()) > b.contentsRect().width()
    ]


def _shot(widget: QWidget, shots: Path, name: str) -> None:
    widget.grab().save(str(shots / f"gui-{name}.png"))


def _click_step(qt: QApplication, window: MainWindow, key: StepKey) -> float:
    item = window._items[key]
    window.tree.scrollToItem(item)
    qt.processEvents()
    point = window.tree.visualItemRect(item).center()
    return _timed(qt, lambda: QTest.mouseClick(window.tree.viewport(), Qt.MouseButton.LeftButton, pos=point))


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
def test_a_large_recipe(qt: QApplication, tmp_path: Path, shots: Path, size: tuple[int, int]) -> None:
    """A build in one variant picked by the mouse, the next step by the keyboard, the profile editor opened."""
    name = f"{size[0]}x{size[1]}"
    window = MainWindow(large_session(tmp_path))
    window.resize(*size)
    window.show()
    qt.processEvents()
    _shot(window, shots, f"{name}-large-start")

    assert _click_step(qt, window, FMT_EIGEN) < AT_ONCE
    assert window.selected == (FMT_EIGEN,)
    assert window.size() == QSize(*size) and not _cut(window)
    assert "[windows-v10-msvc-msvc_2026_18-msvc2026]" in window.details_text()  # its short name in the title
    _shot(window, shots, f"{name}-large-build")

    before = window.selected
    assert _timed(qt, lambda: QTest.keyClick(window.tree, Qt.Key.Key_Down)) < AT_ONCE
    assert window.selected != before and window.size() == QSize(*size)

    editor = ProfileEditor.open(window.vm, new=True)
    assert isinstance(editor, ProfileEditor)
    dialog = ProfileEditorDialog(editor, window)
    dialog.show()
    qt.processEvents()
    assert dialog.width() <= size[0] and dialog.height() <= size[1] and not _cut(dialog)
    _shot(dialog, shots, f"{name}-large-editor")
    dialog.reject()  # untouched: closed without a question
    assert not dialog.isVisible()
    window.close()


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
def test_a_run_then_a_failure(qt: QApplication, tmp_path: Path, shots: Path, size: tuple[int, int]) -> None:
    """A profile picked, run by the Run button; then a failure followed to its log and its problems."""
    name = f"{size[0]}x{size[1]}"
    window = MainWindow(smoke_session(tmp_path))
    window.resize(*size)
    window.show()
    qt.processEvents()
    window.profile.setCurrentText("happy")
    QTest.mouseClick(window.run_button, Qt.MouseButton.LeftButton)
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.SUCCESS)
    assert window.size() == QSize(*size) and not _cut(window)
    assert _click_step(qt, window, SHELL) < AT_ONCE and window.log.toPlainText()
    _shot(window, shots, f"{name}-smoke-happy")

    window.profile.setCurrentText("faults")
    QTest.mouseClick(window.run_button, Qt.MouseButton.LeftButton)
    _until(qt, lambda: window.vm.state().run.phase is RunPhase.FAILED)
    assert window.size() == QSize(*size) and not _cut(window)
    assert window.problems.topLevelItemCount() > 0
    _shot(window, shots, f"{name}-smoke-faults")
    window.close()
