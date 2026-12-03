"""What the tests of the TUI and the GUI share: a session of the smoke recipe in a folder of its own."""

from pathlib import Path

from csorchestrator.application.session import Session
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.scope import PerVariant, Variant
from tests.smoke import smoke_recipe

SLEEP, SHELL, LONG = StepKey("sleep"), StepKey("shell"), StepKey("long-output")
DEBUG = StepKey("build", PerVariant(Variant("debug")))
RELEASE = StepKey("build", PerVariant(Variant("release")))


def smoke_session(tmp_path: Path) -> Session:
    project = tmp_path / "project"
    project.mkdir()
    session = Session.open(smoke_recipe.create_recipe(), project, tmp_path / "workspace").value
    assert session is not None
    return session
