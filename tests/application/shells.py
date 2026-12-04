"""What the tests of the TUI and the GUI share: a session of the smoke recipe in a folder of its own."""

from pathlib import Path, PurePosixPath

from csorchestrator.api.recipe import Recipe
from csorchestrator.application.session import Session
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.scope import PerVariant, Variant
from tests.smoke import smoke_recipe
from tests.smoke.remotes import TestRepo, make_test_repo

SLEEP, SHELL, LONG = StepKey("sleep"), StepKey("shell"), StepKey("long-output")
DEBUG = StepKey("build", PerVariant(Variant("debug")))
RELEASE = StepKey("build", PerVariant(Variant("release")))


def smoke_session(tmp_path: Path) -> Session:
    project = tmp_path / "project"
    project.mkdir()
    session = Session.open(smoke_recipe.create_recipe(), project, tmp_path / "workspace").value
    assert session is not None
    return session


ALPHA, BETA, GAMMA = StepKey("alpha"), StepKey("beta"), StepKey("gamma")
CHECKOUTS = (ALPHA, BETA, GAMMA)


def checkout_session(tmp_path: Path) -> tuple[Session, TestRepo]:
    """Three checkouts of a local bare repository (one group: ``checkout``), then a step of the smoke project."""
    repo = make_test_repo(tmp_path / "remote")
    project = tmp_path / "project"
    project.mkdir()
    url = repo.origin.as_uri()
    steps = (
        Checkout(id="alpha", url=url, ref="main", folder=PurePosixPath("src/alpha")),
        Checkout(id="beta", url=url, ref="dev", folder=PurePosixPath("src/beta")),
        Checkout(id="gamma", url=url, ref="v0.0.1", folder=PurePosixPath("src/gamma")),
        smoke_recipe.Sleep(id="sleep", seconds=0.1),
    )
    recipe = Recipe(name="checkouts", steps=steps, extensions=(smoke_recipe.smoke,))
    session = Session.open(recipe, project, tmp_path / "workspace").value
    assert session is not None
    return session, repo
