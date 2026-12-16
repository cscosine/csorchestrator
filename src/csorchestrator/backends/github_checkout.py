"""The GitHub handler of ``Checkout``: an ``actions/checkout`` step. A runner starts empty, so every mode is a fresh
clone; the extras are for a developer's checkout and fail here. Submodules: all through the action's own
``submodules: recursive``; some, named by path, by a step of plain git after it (the action takes no paths)."""

import shlex
from enum import StrEnum
from pathlib import PurePosixPath

from csorchestrator.backends.github import GitHubContext, on_runner
from csorchestrator.domain.checkout import Checkout, Submodules
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.foundation.git import normalise_url

ACTIONS_CHECKOUT = "actions/checkout@v6"
GITHUB_HOST = "github.com"


class GitHubCheckoutCode(StrEnum):
    NOT_ON_GITHUB = "checkout.github.host"
    LOCAL_ONLY = "checkout.github.local-only"
    LOCAL_PATH = "checkout.github.local-path"


def checkout_fragment(step: Checkout, context: GitHubContext) -> Result[None]:
    if context.action != step.default:
        return Result.failure(
            [
                Diagnostic.error(
                    GitHubCheckoutCode.LOCAL_ONLY,
                    f"the {context.action.name!r} extra of a checkout is for a local checkout, not a workflow",
                    step=step.key,
                )
            ]
        )
    if step.local_path is not None:
        return Result.failure(
            [
                Diagnostic.error(
                    GitHubCheckoutCode.LOCAL_PATH,
                    f"{step.local_path} is a folder of this machine: a workflow checks out {step.url}",
                    step=step.key,
                )
            ]
        )
    url = normalise_url(step.url)
    if url.host != GITHUB_HOST:
        return Result.failure(
            [
                Diagnostic.error(
                    GitHubCheckoutCode.NOT_ON_GITHUB,
                    f"{step.url} is not a repository on {GITHUB_HOST}: actions/checkout cannot clone it",
                    step=step.key,
                )
            ]
        )
    with_: dict[str, str] = {
        "repository": url.path,
        "ref": step.ref,
        "path": on_runner(step.folder),
        "fetch-depth": str(step.depth or 0),  # 0: the whole history
    }
    if step.secret is not None:
        with_["token"] = _secret(step.secret)
    if step.submodules is Submodules.ALL:
        with_["submodules"] = "recursive"  # at fetch-depth, with the token
    context.add({"name": f"Checkout {step.id} ({step.ref})", "uses": ACTIONS_CHECKOUT, "with": with_})
    if isinstance(step.submodules, tuple):
        context.add(_some_submodules(step, step.submodules))
    return Result.success(None)


def _secret(name: str) -> str:
    return f"${{{{ secrets.{name} }}}}"


def _some_submodules(step: Checkout, paths: tuple[PurePosixPath, ...]) -> dict[str, object]:
    """``git submodule update`` of ``paths`` in the checkout, at its depth; the secret, when there is one, sent to
    github.com as a header for this command only (as locally: ``foundation.git.HttpToken``)."""
    depth = [] if step.depth is None else [f"--depth={step.depth}"]
    update = shlex.join(["git", "submodule", "update", "--init", "--recursive", *depth, "--", *map(str, paths)])
    workflow_step: dict[str, object] = {
        "name": f"Checkout submodules of {step.id}",
        "shell": "bash",
        "working-directory": on_runner(step.folder),
        "run": update,
    }
    if step.secret is not None:
        workflow_step["env"] = {"TOKEN": _secret(step.secret)}
        workflow_step["run"] = "\n".join(
            [
                "basic=$(printf 'x-access-token:%s' \"$TOKEN\" | base64 | tr -d '\\n')",
                "export GIT_CONFIG_COUNT=2",
                "export GIT_CONFIG_KEY_0=http.https://github.com/.extraheader GIT_CONFIG_VALUE_0=",  # clears the others
                "export GIT_CONFIG_KEY_1=http.https://github.com/.extraheader",
                'export GIT_CONFIG_VALUE_1="AUTHORIZATION: basic $basic"',
                update,
                "",
            ]
        )
    return workflow_step
