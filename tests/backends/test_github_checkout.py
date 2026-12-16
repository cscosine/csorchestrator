from pathlib import Path, PurePosixPath

from csorchestrator.backends.backend import RunInfo
from csorchestrator.backends.github import GitHubBackend
from csorchestrator.backends.github_checkout import GitHubCheckoutCode, checkout_fragment
from csorchestrator.domain.checkout import STATUS, Checkout, CheckoutMode, Submodules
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
        folder=PurePosixPath("qt6"),
        depth=1,
        secret="ACTIONS_ORG_ACCESS",
    )
    result, steps = _fragment(qt)
    assert result.ok and steps == [
        {
            "name": "Checkout qt6 (v6.12.0)",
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
            "name": "Checkout core (main)",
            "uses": "actions/checkout@v6",
            "with": {"repository": "cscosine/csCore", "ref": "main", "path": "_csw/src/csCore", "fetch-depth": "0"},
        }
    ]


def _nanobind(**fields: object) -> Checkout:
    values: dict[str, object] = {
        "url": "https://github.com/cscosine/nanobind.git",
        "ref": "v3.1.0",
        "folder": PurePosixPath("nanobind"),
    } | fields
    return Checkout(id="nanobind", **values)  # type: ignore[arg-type]


def test_every_submodule_through_the_action() -> None:
    result, steps = _fragment(_nanobind(depth=1, submodules=Submodules.ALL))
    assert result.ok and steps == [
        {
            "name": "Checkout nanobind (v3.1.0)",
            "uses": "actions/checkout@v6",
            "with": {
                "repository": "cscosine/nanobind",
                "ref": "v3.1.0",
                "path": "_csw/nanobind",
                "fetch-depth": "1",
                "submodules": "recursive",
            },
        }
    ]


def test_some_submodules_by_plain_git_after_the_action() -> None:
    paths = (PurePosixPath("ext/robin_map"), PurePosixPath("ext/with space"))
    result, steps = _fragment(_nanobind(depth=1, submodules=paths))
    assert result.ok and len(steps) == 2 and "submodules" not in steps[0]["with"]  # type: ignore[index]
    assert steps[1] == {
        "name": "Checkout submodules of nanobind",
        "shell": "bash",
        "working-directory": "_csw/nanobind",
        "run": "git submodule update --init --recursive --depth=1 -- ext/robin_map 'ext/with space'",
    }
    (_, private) = _fragment(_nanobind(submodules=paths[:1], secret="ORG_TOKEN"))[1]
    assert private["env"] == {"TOKEN": "${{ secrets.ORG_TOKEN }}"}  # type: ignore[index]
    run = private["run"].splitlines()  # type: ignore[index]
    assert run[-1] == "git submodule update --init --recursive -- ext/robin_map" and "$TOKEN" in run[0]
    assert run[1:5] == [
        "export GIT_CONFIG_COUNT=2",
        "export GIT_CONFIG_KEY_0=http.https://github.com/.extraheader GIT_CONFIG_VALUE_0=",
        "export GIT_CONFIG_KEY_1=http.https://github.com/.extraheader",
        'export GIT_CONFIG_VALUE_1="AUTHORIZATION: basic $basic"',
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
