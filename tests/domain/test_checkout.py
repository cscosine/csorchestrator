from pathlib import PurePosixPath

import pytest

from csorchestrator.domain.checkout import CHECKOUT, CHECKOUT_CLEAN_MODE, Checkout, CheckoutCode, CheckoutMode
from csorchestrator.domain.claims import ClaimCode
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.plan import Reused, make_plan
from csorchestrator.domain.profile import ALL

SSH = "git@github.com:cscosine/csCore.git"
HTTPS = "https://github.com/cscosine/csCore"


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
    ],
)
def test_the_rules_of_a_checkout(fields: dict[str, object], code: CheckoutCode) -> None:
    assert [d.code for d in _checkout("core", **fields).validate()] == [code]
    assert _checkout().validate() == ()


def test_the_same_repository_in_ssh_and_https_is_the_same_work() -> None:
    plan = make_plan([_checkout("a"), _checkout("b", url=HTTPS)], ALL).value
    assert plan is not None and plan.entries[1].decision == Reused(by=StepKey("a"))


def test_another_ref_in_the_same_folder_is_a_conflict() -> None:
    result = make_plan([_checkout("a"), _checkout("b", ref="dev")], ALL)
    assert [d.code for d in result.errors] == [ClaimCode.CONFLICT]
    assert make_plan([_checkout("a"), _checkout("b", depth=1)], ALL).errors[0].code is ClaimCode.CONFLICT


def test_the_clean_mode_is_destructive_at_every_run() -> None:
    assert _checkout().default == CHECKOUT and not CHECKOUT.destructive
    assert _checkout(mode=CheckoutMode.CLEAN).default == CHECKOUT_CLEAN_MODE and CHECKOUT_CLEAN_MODE.destructive
    assert [a.name for a in _checkout().extras] == ["status", "diff", "clean"]
