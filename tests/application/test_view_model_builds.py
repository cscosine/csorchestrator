"""The view-model and the builds: the configurations the step commands run on, a build's state on disk."""

import time
from pathlib import Path

import pytest

from csorchestrator.application import presentation
from csorchestrator.application.session import Session
from csorchestrator.application.view_model import Confirm, Done, Refused, RunPhase, RunViewModel, ViewCode
from csorchestrator.domain.cscmake_build import CACHE
from csorchestrator.domain.key import StepKey
from csorchestrator.engine.clean import Area, CleanCode
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE
from tests.application.shells import BUILDS_RECIPE, FMT, FMT_BUILD, ONE, PARANOID, PLAIN, TWO


def _vm(tmp_path: Path) -> RunViewModel:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    session = Session.open(BUILDS_RECIPE, project, tmp_path / "workspace").value
    assert session is not None
    return RunViewModel(session)


def _said(vm: RunViewModel, key: StepKey) -> list[str]:
    deadline = time.monotonic() + 10
    while vm.running:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert vm.state().run.phase is RunPhase.SUCCESS
    return [line.text for line in vm.log(key)]


def test_the_configurations_of_the_selection(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    assert vm.configurations_form(PLAIN) is None  # a step without configurations: no toggles
    form = vm.configurations_form(ONE, TWO)
    assert form is not None and form.options == (DEBUG, RELEASE, PARANOID) and form.on == {DEBUG, RELEASE, PARANOID}
    assert form.enabled
    vm.set_configuration(RELEASE, False)
    form = vm.configurations_form(ONE, TWO)
    assert form is not None and form.on == {DEBUG, PARANOID}
    assert presentation.configuration_tip(RELEASE).startswith("Retry and the actions of the selection run on release")


def test_the_step_commands_run_on_the_configurations_on(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    vm.extra("say", ONE, TWO)
    assert _said(vm, ONE) == ["say: debug, release"] and _said(vm, TWO) == ["say: release, paranoid"]
    vm.set_configuration(RELEASE, False)
    vm.extra("say", ONE, TWO, PLAIN)
    assert _said(vm, ONE) == ["say: debug"] and _said(vm, TWO) == ["say: paranoid"] and _said(vm, PLAIN) == ["say: "]
    vm.retry(ONE)
    assert _said(vm, ONE) == ["run: debug"]
    vm.set_configuration(DEBUG, False)
    refused = vm.retry(ONE, TWO)
    assert isinstance(refused, Refused) and [d.code for d in refused.diagnostics] == [ViewCode.NO_CONFIGURATION]
    assert "one: none of its configurations is on (debug, release)" in refused.diagnostics[0].message
    vm.set_configuration(RELEASE, True)  # on again
    vm.retry(ONE)
    assert _said(vm, ONE) == ["run: release"]


def test_a_build_shows_its_state_on_disk(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    debug = FMT_BUILD.build_folder(DEBUG)
    assert debug is None  # the source is named by the session
    vm = _vm(tmp_path)
    row = vm.state().row(FMT)
    assert row.build is not None and row.configurations == (DEBUG, RELEASE)
    assert row.build.on_disk == "not configured"
    folder = row.build.step.build_folder(DEBUG)
    assert folder is not None
    (workspace / folder).mkdir(parents=True)
    (workspace / folder / CACHE).write_text("", encoding="utf-8")
    row = _vm(tmp_path).state().row(FMT)
    assert row.build is not None and row.build.on_disk == "configured debug"
    build = next(s for s in presentation.step_sections(row) if s.title == "build")
    assert [f.name for f in build.fields][-1] == "on disk" and "on disk: configured debug" in presentation.step_details(
        row
    )


def test_the_confirmation_names_the_configurations_and_what_is_deleted(tmp_path: Path) -> None:
    vm = _vm(tmp_path)
    vm.set_configuration(RELEASE, False)
    asked = vm.extra("delete-build", FMT)
    assert isinstance(asked, Confirm)
    variant = FMT_BUILD.variant.name if FMT_BUILD.variant is not None else ""
    assert asked.question == (
        f"destructive: build/fmt [{variant}] (delete-build on debug; deletes build/{variant}/fmt/debug). Go on?"
    )


def _deleted(vm: RunViewModel) -> None:
    deadline = time.monotonic() + 10
    while vm.deleting:
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_clean_the_builds_in_the_background(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Moved aside at once (the build's state on disk read again), deleted on a thread; a failure is a notice."""
    workspace = tmp_path / "workspace"
    vm = _vm(tmp_path)
    folder = vm.state().row(FMT).build.step.build_folder(DEBUG)  # type: ignore[union-attr]
    assert folder is not None
    (workspace / folder).mkdir(parents=True)
    (workspace / folder / CACHE).write_text("", encoding="utf-8")
    vm = _vm(tmp_path)
    asked = vm.clean_workspace(Area.BUILD)
    assert isinstance(asked, Confirm) and asked.question.startswith("delete the build folders (build)")
    assert asked.go() == Done("1 deleted in the build folders (build)")
    assert vm.state().row(FMT).build.on_disk == "not configured"  # type: ignore[union-attr]
    _deleted(vm)
    assert list((workspace / "build").iterdir()) == []  # the hidden copy gone too

    (workspace / "install" / "v1").mkdir(parents=True)

    def fails(path: Path) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr("csorchestrator.engine.clean.delete_path", fails)
    asked = vm.clean_workspace(Area.INSTALL)
    assert isinstance(asked, Confirm) and isinstance(asked.go(), Done)
    _deleted(vm)
    [notice] = vm.state().run.notices
    assert notice.code == CleanCode.FAILED and "(moved aside) not deleted: in use" in notice.message
