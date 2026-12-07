from pathlib import Path, PurePosixPath

import pytest

from csorchestrator.domain.checkout import (
    CHECKOUT,
    CHECKOUT_RESET_MODE,
    Checkout,
    CheckoutChoice,
    CheckoutCode,
    CheckoutMode,
    Submodules,
    choose_checkouts,
)
from csorchestrator.domain.claims import ClaimCode
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Reused, make_plan
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.step import Step

SSH = "git@github.com:cscosine/csCore.git"
HTTPS = "https://github.com/cscosine/csCore"
OWN = Path(Path.cwd().anchor, "w", "csCore")  # absolute on every platform (with a drive on Windows)


def _checkout(step_id: str = "core", **fields: object) -> Checkout:
    values: dict[str, object] = {"url": SSH, "ref": "main", "folder": PurePosixPath("src/csCore")} | fields
    return Checkout(id=step_id, **values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"url": " "}, CheckoutCode.URL),
        ({"ref": ""}, CheckoutCode.REF),
        ({"folder": PurePosixPath("/abs")}, CheckoutCode.FOLDER),
        ({"folder": PurePosixPath("src/../..")}, CheckoutCode.FOLDER),
        ({"folder": PurePosixPath(".")}, CheckoutCode.FOLDER),
        ({"depth": 0}, CheckoutCode.DEPTH),
        ({"submodules": ()}, CheckoutCode.SUBMODULES),
        ({"submodules": (PurePosixPath("/ext/a"),)}, CheckoutCode.SUBMODULES),
        ({"submodules": (PurePosixPath("ext/../../a"),)}, CheckoutCode.SUBMODULES),
        ({"submodules": (PurePosixPath("."),)}, CheckoutCode.SUBMODULES),
    ],
)
def test_the_rules_of_a_checkout(fields: dict[str, object], code: CheckoutCode) -> None:
    assert [d.code for d in _checkout("core", **fields).validate()] == [code]
    assert _checkout().validate() == ()


def test_the_submodules_of_a_checkout_are_in_its_settings_and_its_claim() -> None:
    assert [k for k, _ in _checkout().settings()] == ["repository", "ref", "depth", "mode", "folder"]
    some = _checkout(submodules=(PurePosixPath("ext/a"), PurePosixPath("ext/b")))
    assert some.validate() == ()
    assert some.settings()[-1] == ("submodules", "ext/a, ext/b")
    assert _checkout(submodules=Submodules.ALL).settings()[-1] == ("submodules", "all")
    assert "submodules all" in _checkout(submodules=Submodules.ALL).claims()[0].content
    result = make_plan([_checkout("a"), _checkout("b", submodules=Submodules.ALL)], ALL)
    assert [d.code for d in result.errors] == [ClaimCode.CONFLICT]


def test_the_same_repository_in_ssh_and_https_is_the_same_work() -> None:
    plan = make_plan([_checkout("a"), _checkout("b", url=HTTPS)], ALL).value
    assert plan is not None and plan.entries[1].decision == Reused(by=StepKey("a"))


def test_another_ref_in_the_same_folder_is_a_conflict() -> None:
    result = make_plan([_checkout("a"), _checkout("b", ref="dev")], ALL)
    assert [d.code for d in result.errors] == [ClaimCode.CONFLICT]
    assert make_plan([_checkout("a"), _checkout("b", depth=1)], ALL).errors[0].code is ClaimCode.CONFLICT


def test_the_clean_mode_is_destructive_at_every_run() -> None:
    assert _checkout().default == CHECKOUT and not CHECKOUT.destructive
    assert _checkout(mode=CheckoutMode.RESET).default == CHECKOUT_RESET_MODE and CHECKOUT_RESET_MODE.destructive
    assert [a.name for a in _checkout().extras] == ["status", "diff", "reset", "delete"]


def test_the_run_mode_then_each_checkouts_own_choice() -> None:
    steps = [_checkout("a"), _checkout("b", folder=PurePosixPath("src/b")), Step(id="other")]
    chosen = choose_checkouts(
        steps, run_mode=CheckoutMode.KEEP, choices={"b": CheckoutChoice(mode=CheckoutMode.RESET, ref="dev")}
    ).value
    assert chosen is not None
    a, b, other = chosen
    assert isinstance(a, Checkout) and isinstance(b, Checkout) and other == steps[2]
    assert (a.mode, a.ref, b.mode, b.ref) == (CheckoutMode.KEEP, "main", CheckoutMode.RESET, "dev")
    assert b.default == CHECKOUT_RESET_MODE  # reset: destructive at every run
    back = choose_checkouts([b], run_mode=CheckoutMode.UPDATE, choices={}).value
    assert back is not None and back[0].default == CHECKOUT


def test_a_folder_of_ones_own_is_kept_as_it_is() -> None:
    (chosen,) = (
        choose_checkouts(
            [_checkout()], run_mode=CheckoutMode.RESET, choices={"core": CheckoutChoice(local_path=OWN)}
        ).value
        or ()
    )
    assert isinstance(chosen, Checkout) and chosen.local_path == OWN
    assert chosen.mode is CheckoutMode.KEEP and chosen.claims() == () and chosen.validate() == ()
    assert [d.code for d in _checkout(local_path=OWN).validate()] == [CheckoutCode.LOCAL_PATH]  # update
    relative = _checkout(local_path=Path("csCore"), mode=CheckoutMode.KEEP)
    assert [d.code for d in relative.validate()] == [CheckoutCode.LOCAL_PATH]


def test_a_depth_of_the_developers_over_the_recipes() -> None:
    def depth(recipe: int | None, chosen: int | None) -> int | None:
        steps = choose_checkouts(
            [_checkout(depth=recipe)], run_mode=None, choices={"core": CheckoutChoice(depth=chosen)}
        ).value
        assert steps is not None and isinstance(steps[0], Checkout)
        return steps[0].depth

    assert (depth(1, None), depth(1, 0), depth(None, 1), depth(1, 5)) == (1, None, 1, 5)  # 0: the full history
    assert CheckoutChoice(depth=0).over(CheckoutChoice(depth=1)).depth == 0


def test_a_choice_for_a_step_that_is_not_a_checkout_is_an_error() -> None:
    result = choose_checkouts([_checkout(), Step(id="other")], run_mode=None, choices={"other": CheckoutChoice()})
    (error,) = result.errors
    assert error.code is CheckoutCode.CHOICE_UNKNOWN and error.hint == "the checkouts: core"


def test_the_recipes_folder_over_ones_own_below() -> None:
    below = CheckoutChoice(local_path=OWN, ref="dev")
    assert CheckoutChoice(recipe_folder=True).over(below) == CheckoutChoice(ref="dev", recipe_folder=True)
    assert CheckoutChoice(local_path=OWN, recipe_folder=False).over(CheckoutChoice()).local_path == OWN


def test_a_choice_over_another() -> None:
    mine = CheckoutChoice(ref="dev")
    assert mine.over(CheckoutChoice(ref="main", mode=CheckoutMode.KEEP)) == CheckoutChoice(
        ref="dev", mode=CheckoutMode.KEEP
    )
