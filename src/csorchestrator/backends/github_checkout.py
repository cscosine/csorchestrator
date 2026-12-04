"""The GitHub handler of ``Checkout``: an ``actions/checkout`` step. A runner starts empty, so every mode is a fresh
clone; the extras are for a developer's checkout and fail here."""

from enum import StrEnum

from csorchestrator.backends.github import GitHubContext
from csorchestrator.domain.checkout import Checkout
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
        "path": str(step.folder),
        "fetch-depth": str(step.depth or 0),  # 0: the whole history
    }
    if step.secret is not None:
        with_["token"] = f"${{{{ secrets.{step.secret} }}}}"
    context.add({"name": step.label, "uses": ACTIONS_CHECKOUT, "with": with_})
    return Result.success(None)
