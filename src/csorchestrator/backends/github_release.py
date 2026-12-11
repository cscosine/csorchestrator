"""The GitHub handlers of the steps of a variant's part of a release (``domain.packaging``): nothing in the workflow
yet. A workflow's variants upload their records and archives as artifacts, merged by a job of their own, with S3f."""

from csorchestrator.backends.github import GitHubContext
from csorchestrator.domain.packaging import PackageStep, RecordStep, ReleaseStep
from csorchestrator.domain.providing import ProvideStep
from csorchestrator.domain.result import Result


def package_fragment(step: PackageStep, context: GitHubContext) -> Result[None]:
    return Result.success(None)


def record_fragment(step: RecordStep, context: GitHubContext) -> Result[None]:
    return Result.success(None)


def release_fragment(step: ReleaseStep, context: GitHubContext) -> Result[None]:
    return Result.success(None)


def provide_fragment(step: ProvideStep, context: GitHubContext) -> Result[None]:
    """The download of the provider's GitHub release comes with S3g; a workflow never has a developer's folder."""
    return Result.success(None)
