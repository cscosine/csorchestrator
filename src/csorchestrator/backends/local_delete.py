"""The ``delete`` extra of every kind of step, locally: what the step claims in the workspace, deleted (B7). The next
run makes it again."""

from enum import StrEnum

from csorchestrator.backends.backend import StepContext
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Step
from csorchestrator.foundation.files import delete_path, describe_size, move_aside, size_of


class DeleteCode(StrEnum):
    NOTHING = "delete.nothing"
    FAILED = "delete.failed"


def delete_claimed(step: Step, context: StepContext) -> Result[None]:
    """Each claimed place moved aside (instant), then deleted: a place that cannot be moved (a file in use) is left
    whole and reported."""
    resources = [claim.resource for claim in step.claims()]
    if not resources:
        return Result.failure(
            [Diagnostic.error(DeleteCode.NOTHING, f"{step.label} owns nothing in the workspace", step=step.key)]
        )
    errors: list[Diagnostic] = []
    for resource in resources:
        path = context.info.workspace / resource.path
        if not path.exists() and not path.is_symlink():
            context.output(f"{path}: not there")
            continue
        size = size_of(path)
        try:
            aside = move_aside(path)
        except OSError as e:
            errors.append(
                Diagnostic.error(
                    DeleteCode.FAILED,
                    f"cannot delete {path}: {e}",
                    step=step.key,
                    hint="a file in it may be in use: close what uses it, then delete again",
                )
            )
            continue
        try:
            delete_path(aside)
        except OSError as e:
            errors.append(
                Diagnostic.error(DeleteCode.FAILED, f"{path} moved to {aside}, not deleted: {e}", step=step.key)
            )
            continue
        context.output(f"deleted {path} ({describe_size(size)})")
    return Result.failure(errors) if errors else Result.success(None)
