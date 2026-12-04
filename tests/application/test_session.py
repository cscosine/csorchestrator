from pathlib import Path, PurePosixPath

from csorchestrator.api.recipe import Recipe
from csorchestrator.application.session import Session
from csorchestrator.domain.checkout import Checkout, CheckoutChoice, CheckoutCode, CheckoutMode
from csorchestrator.domain.profile import AllSteps, Profile, Selection
from csorchestrator.engine.profiles import LOCAL_FILE, ProfilesCode

EVERYTHING = (Selection(target=AllSteps()),)


def _session(tmp_path: Path, local: str = "", profiles: tuple[Profile, ...] = ()) -> Session:
    project = tmp_path / "project"
    project.mkdir()
    (project / LOCAL_FILE).write_text(local, encoding="utf-8")
    steps = tuple(
        Checkout(id=name, url=f"git@github.com:cscosine/{name}.git", ref="main", folder=PurePosixPath(f"src/{name}"))
        for name in ("a", "b", "c", "d")
    )
    session = Session.open(Recipe(name="r", steps=steps, profiles=profiles), project, tmp_path / "ws").value
    assert session is not None
    return session


def _modes(session: Session, profile: str = "all", mode: CheckoutMode | None = None) -> dict[str, str]:
    plan = session.plan(profile, mode).value
    assert plan is not None
    return {e.step.id: e.step.mode.value for e in plan.entries if isinstance(e.step, Checkout)}


def test_the_run_mode_the_profile_then_the_developers_file(tmp_path: Path) -> None:
    profile = Profile(
        name="dev",
        selections=EVERYTHING,
        checkouts=(("b", CheckoutChoice(mode=CheckoutMode.KEEP)), ("c", CheckoutChoice(mode=CheckoutMode.KEEP))),
    )
    session = _session(tmp_path, '[repos.c]\nmode = "reset"\n[repos.d]\nref = "dev"\n', (profile,))
    assert _modes(session) == {"a": "update", "b": "update", "c": "reset", "d": "update"}
    assert _modes(session, "dev", CheckoutMode.UPDATE) == {"a": "update", "b": "keep", "c": "reset", "d": "update"}
    assert _modes(session, "all", CheckoutMode.KEEP) == {"a": "keep", "b": "keep", "c": "reset", "d": "keep"}
    plan = session.plan("all").value
    assert plan is not None and [e.step.ref for e in plan.entries if isinstance(e.step, Checkout)][3] == "dev"


def test_a_local_path_is_relative_to_the_file_and_kept(tmp_path: Path) -> None:
    session = _session(tmp_path, '[repos.a]\npath = "../mine/a"\n')
    plan = session.plan("all", CheckoutMode.RESET).value
    assert plan is not None
    a = plan.entries[0].step
    assert isinstance(a, Checkout) and a.local_path == (tmp_path / "mine" / "a").resolve()
    assert a.mode is CheckoutMode.KEEP and not a.default.destructive


def test_a_choice_for_an_unknown_checkout_fails_the_plan(tmp_path: Path) -> None:
    session = _session(tmp_path, '[repos.typo]\nmode = "keep"\n')
    assert [d.code for d in session.plan("all").errors] == [CheckoutCode.CHOICE_UNKNOWN]


def test_a_wrong_file_does_not_open(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / LOCAL_FILE).write_text("[repos.a]\nwhat = 1\n", encoding="utf-8")
    result = Session.open(Recipe(name="r", steps=()), project, tmp_path / "ws")
    assert [d.code for d in result.errors] == [ProfilesCode.KEY_UNKNOWN]
