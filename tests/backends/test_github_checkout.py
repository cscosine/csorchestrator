from pathlib import Path, PurePosixPath

from csorchestrator.backends.backend import RunInfo
from csorchestrator.backends.github import GitHubBackend
from csorchestrator.backends.github_checkout import GitHubCheckoutCode, checkout_fragment
from csorchestrator.domain.checkout import STATUS, Checkout, CheckoutMode
from csorchestrator.domain.claims import ClaimTable
from csorchestrator.domain.plan import Plan
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Action
from csorchestrator.foundation.cancel import CancellationToken


def _fragment(step: Checkout, action: Action | None = None) -> tuple[Result[None], list[object]]:
    info = RunInfo(
        run_id="r",
        plan=Plan(profile=ALL, entries=()),
        workspace=Path("unused"),
        token=CancellationToken(),
        publish=lambda event: None,
        claims=ClaimTable(),
    )
    run = GitHubBackend().begin(info)
    result = checkout_fragment(step, run.context(step, action or step.default))
    return result, [s for f in run.fragments for s in f.workflow_steps]


def test_the_workflow_step_of_a_checkout() -> None:
    qt = Checkout(
        id="qt6",
        title="Qt 6",
        url="git@github.com:qt/qt5.git",
        ref="v6.12.0",
        folder=PurePosixPath("_csw/qt6"),
        depth=1,
        secret="ACTIONS_ORG_ACCESS",
    )
    result, steps = _fragment(qt)
    assert result.ok and steps == [
        {
            "name": "Qt 6",
            "uses": "actions/checkout@v6",
            "with": {
                "repository": "qt/qt5",
                "ref": "v6.12.0",
                "path": "_csw/qt6",
                "fetch-depth": "1",
                "token": "${{ secrets.ACTIONS_ORG_ACCESS }}",
            },
        }
    ]
    core = Checkout(id="core", url="https://github.com/cscosine/csCore", ref="main", folder=PurePosixPath("src/csCore"))
    assert _fragment(core)[1] == [
        {
            "name": "core",
            "uses": "actions/checkout@v6",
            "with": {"repository": "cscosine/csCore", "ref": "main", "path": "src/csCore", "fetch-depth": "0"},
        }
    ]


def test_a_repository_off_github_and_the_extras_fail() -> None:
    local = Checkout(id="local", url="file:///srv/git/x.git", ref="main", folder=PurePosixPath("src/x"))
    assert [d.code for d in _fragment(local)[0].errors] == [GitHubCheckoutCode.NOT_ON_GITHUB]
    core = Checkout(id="core", url="https://github.com/cscosine/csCore", ref="main", folder=PurePosixPath("src/csCore"))
    result, steps = _fragment(core, STATUS)
    assert [d.code for d in result.errors] == [GitHubCheckoutCode.LOCAL_ONLY] and steps == []


def test_your_own_checkout_cannot_be_in_a_workflow() -> None:
    mine = Checkout(
        id="core",
        url="https://github.com/cscosine/csCore",
        ref="main",
        folder=PurePosixPath("src/csCore"),
        local_path=Path("/home/me/csCore"),
        mode=CheckoutMode.KEEP,
    )
    assert [d.code for d in _fragment(mine)[0].errors] == [GitHubCheckoutCode.LOCAL_PATH]
