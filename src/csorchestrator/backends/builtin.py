"""csorchestrator's handlers of its own step kinds, one table per backend: every kind of ``domain`` in each backend
(a test checks it). A project's own kinds come as extensions (``api.extension``)."""

from csorchestrator.backends.backend import Handlers
from csorchestrator.backends.command_build import check_commands, commands_fragment, run_commands
from csorchestrator.backends.consumer import check_consumer, consumer_fragment, run_consumer
from csorchestrator.backends.github import GitHubContext
from csorchestrator.backends.github_checkout import checkout_fragment
from csorchestrator.backends.github_cscmake import cscmake_fragment
from csorchestrator.backends.github_quality import quality_fragment
from csorchestrator.backends.github_release import (
    deployment_fragment,
    package_fragment,
    provide_fragment,
    record_fragment,
    release_fragment,
    system_fragment,
)
from csorchestrator.backends.local import LocalContext
from csorchestrator.backends.local_checkout import run_checkout
from csorchestrator.backends.local_cscmake import check_cscmake, run_cscmake
from csorchestrator.backends.local_provide import run_provide
from csorchestrator.backends.local_quality import check_quality, run_quality
from csorchestrator.backends.local_release import run_deployment, run_package, run_record, run_release
from csorchestrator.backends.local_system import run_system
from csorchestrator.backends.smoke import check_smoke, run_smoke, smoke_fragment
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.command_build import CommandBuild
from csorchestrator.domain.consumer_step import ConsumerStep
from csorchestrator.domain.cscmake_build import CsCMakeBuild
from csorchestrator.domain.packaging import DeploymentStep, PackageStep, RecordStep, ReleaseStep
from csorchestrator.domain.provide_step import ProvideStep
from csorchestrator.domain.quality_step import QualityStep
from csorchestrator.domain.smoke_step import SmokeStep
from csorchestrator.domain.system_step import SystemStep

LOCAL: Handlers[LocalContext] = Handlers()
LOCAL.handles(Checkout)(run_checkout)
LOCAL.handles(CsCMakeBuild)(run_cscmake)
LOCAL.checks(CsCMakeBuild)(check_cscmake)
LOCAL.handles(CommandBuild)(run_commands)
LOCAL.checks(CommandBuild)(check_commands)
LOCAL.handles(PackageStep)(run_package)
LOCAL.handles(DeploymentStep)(run_deployment)
LOCAL.handles(RecordStep)(run_record)
LOCAL.handles(ReleaseStep)(run_release)
LOCAL.handles(ProvideStep)(run_provide)
LOCAL.handles(SystemStep)(run_system)
LOCAL.handles(QualityStep)(run_quality)
LOCAL.checks(QualityStep)(check_quality)
LOCAL.handles(ConsumerStep)(run_consumer)
LOCAL.checks(ConsumerStep)(check_consumer)
LOCAL.handles(SmokeStep)(run_smoke)
LOCAL.checks(SmokeStep)(check_smoke)

GITHUB: Handlers[GitHubContext] = Handlers()
GITHUB.handles(Checkout)(checkout_fragment)
GITHUB.handles(CsCMakeBuild)(cscmake_fragment)
GITHUB.handles(CommandBuild)(commands_fragment)
GITHUB.handles(PackageStep)(package_fragment)
GITHUB.handles(DeploymentStep)(deployment_fragment)
GITHUB.handles(RecordStep)(record_fragment)
GITHUB.handles(ReleaseStep)(release_fragment)
GITHUB.handles(ProvideStep)(provide_fragment)
GITHUB.handles(SystemStep)(system_fragment)
GITHUB.handles(QualityStep)(quality_fragment)
GITHUB.handles(ConsumerStep)(consumer_fragment)
GITHUB.handles(SmokeStep)(smoke_fragment)
