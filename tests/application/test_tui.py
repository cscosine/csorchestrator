"""The TUI driven by Textual's pilot, headless."""

import asyncio
import time
from collections.abc import Callable
from pathlib import Path

import pytest

pytest.importorskip("textual")

from textual.pilot import Pilot  # noqa: E402
from textual.widgets import Button, RichLog, Select, Static, Tree  # noqa: E402

from csorchestrator.application.tui import CsorchestratorTui  # noqa: E402
from csorchestrator.application.tui.app import ActionButton, ConfirmScreen  # noqa: E402
from csorchestrator.application.view_model import RunPhase, StepStatus  # noqa: E402
from tests.application.shells import LONG, SHELL, SLEEP, smoke_session  # noqa: E402
from tests.smoke import smoke_recipe  # noqa: E402


async def _until(pilot: Pilot[None], condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        await pilot.pause(0.02)
    await pilot.pause()  # the last changes drawn


def _label(app: CsorchestratorTui, key: object) -> str:
    return str(app._step_nodes[key].label)  # type: ignore[index]


def _button(app: CsorchestratorTui, label: str) -> ActionButton:
    return next(b for b in app.query(ActionButton) if str(b.label) == label)


def test_run_select_extra_stop(tmp_path: Path) -> None:
    session = smoke_session(tmp_path)

    async def scenario() -> None:
        app = CsorchestratorTui(session)
        async with app.run_test(size=(160, 50)) as pilot:
            assert _label(app, SHELL).startswith("+ ") and "variant debug" in str(app._step_nodes)
            assert "no run yet" in str(app.query_one("#run-line", Static).render())

            app.query_one("#profile", Select).value = "faults"  # a preview
            await pilot.pause()
            assert _label(app, SHELL).startswith("- ")

            app.query_one("#profile", Select).value = "happy"
            await pilot.click("#run")
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.SUCCESS)
            assert "✔ shell" in _label(app, SHELL) and "success" in _label(app, LONG)
            assert app.query_one("#run", Button).disabled is False

            tree = app.query_one(Tree)
            tree.move_cursor(app._step_nodes[LONG])
            await pilot.pause()
            assert app.selected == LONG and len(app.query_one("#log", RichLog).lines) == 2000

            tree.move_cursor(app._step_nodes[SHELL])
            await pilot.pause()
            _button(app, "clean ⚠").press()
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.click("#yes")
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.SUCCESS and not app.vm.running)
            assert not (session.workspace / smoke_recipe.OUTPUT).exists()

            _button(app, "clean ⚠").press()  # asked again, and refused this time
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert app.vm.state().run.profile == "extra" and not isinstance(app.screen, ConfirmScreen)

            await pilot.press("t")  # retry the selected step
            await _until(pilot, lambda: app.vm.state().run.profile == "retry" and not app.vm.running)
            assert (session.workspace / smoke_recipe.OUTPUT).exists()

            await pilot.press("r")
            await _until(pilot, lambda: app.vm.state().row(SLEEP).status is StepStatus.RUNNING)
            assert app.query_one("#stop", Button).disabled is False
            await pilot.press("r")  # refused while running: a notification, nothing else
            await pilot.press("s")
            await _until(pilot, lambda: app.vm.state().run.phase is RunPhase.INTERRUPTED)
            assert "interrupted" in _label(app, SLEEP)

            await pilot.click("#clean")
            await pilot.pause()
            await pilot.click("#yes")
            await pilot.pause()
            assert app.vm.state().row(SHELL).last is None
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
