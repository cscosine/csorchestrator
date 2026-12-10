"""The TUI used as a developer does (S2h): by keys alone, at 100×30 and 200×60, on the smoke recipe and on a recipe
as large as tpbl's. Checked at each step: the keys reach what they should from the start, the bar and the buttons fit
the screen; a screenshot (SVG) of each step to review."""

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Tree

from csorchestrator.application.tui import CsorchestratorTui
from csorchestrator.application.tui.app import ActionButton
from csorchestrator.application.tui.profile_editor import ProfileEditorScreen, ToggleBox
from csorchestrator.application.view_model import RunPhase
from tests.application.shells import smoke_session
from tests.usability.large_recipe import large_session

pytestmark = pytest.mark.usability

SIZES = ((100, 30), (200, 60))


async def _until(pilot: Pilot[Any], condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        await pilot.pause(0.02)
    await pilot.pause()


def _off_screen(app: CsorchestratorTui, size: tuple[int, int]) -> list[str]:
    """The bar's widgets and the action buttons that do not fit the screen, or their label."""
    found = [w.id or type(w).__name__ for w in app.query("#bar > *") if w.region.right > size[0]]
    for button in app.query(ActionButton):
        if button.region.right > size[0] or len(str(button.label)) > button.region.width:
            found.append(str(button.label))
    return found


def _shot(app: CsorchestratorTui, shots: Path, name: str) -> None:
    app.save_screenshot(f"tui-{name}.svg", path=str(shots))


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
def test_a_large_recipe_by_keys(tmp_path: Path, shots: Path, size: tuple[int, int]) -> None:
    """The keys move in the steps from the start; a build's actions fit; the editor's checkboxes say their names."""
    name = f"{size[0]}x{size[1]}"

    async def drive() -> None:
        app = CsorchestratorTui(large_session(tmp_path))
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            assert isinstance(app.focused, Tree) and app.focused.id == "steps"
            _shot(app, shots, f"{name}-large-start")
            before = app.vm.state().selected
            for _ in range(30):
                await pilot.press("down")
            await pilot.pause()
            assert app.vm.state().selected != before
            assert not _off_screen(app, size)
            _shot(app, shots, f"{name}-large-build")

            app.open_editor(new=True)
            await pilot.pause()
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, ProfileEditorScreen)
            if size[0] >= 200:  # at 100 columns a long variant name may end in "…"
                cut = [str(b.label) for b in screen.query(ToggleBox) if len(str(b.label)) + 4 > b.region.width]
                assert not cut
            assert all(b.region.right <= size[0] for b in screen.query(Button))
            _shot(app, shots, f"{name}-large-editor")
            await pilot.press("escape")  # untouched: closed without a question
            await pilot.pause()
            assert not isinstance(app.screen, ProfileEditorScreen)

    asyncio.run(drive())


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
def test_a_run_then_a_failure_by_keys(tmp_path: Path, shots: Path, size: tuple[int, int]) -> None:
    """The profile picked and run by keys; then a failure, its problems shown by ``p``."""
    name = f"{size[0]}x{size[1]}"

    async def drive() -> None:
        app = CsorchestratorTui(smoke_session(tmp_path))
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await pilot.press("shift+tab")  # from the steps back to the bar's last widget, then to the profile
            for _ in range(10):
                if app.focused is not None and app.focused.id == "profile":
                    break
                await pilot.press("shift+tab")
            assert app.focused is not None and app.focused.id == "profile"
            await pilot.press("enter", "down", "enter")  # the second profile: happy
            await pilot.press("r")
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.SUCCESS)
            assert app.vm.state().run.profile == "happy" and not _off_screen(app, size)
            _shot(app, shots, f"{name}-smoke-happy")

            await pilot.press("enter", "down", "enter")  # the focus stayed on the profile: faults
            await pilot.press("r")
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.FAILED)
            await pilot.press("p")
            await pilot.pause()
            assert app.focused is not None and app.focused.id == "problems"
            _shot(app, shots, f"{name}-smoke-faults")

    asyncio.run(drive())
