"""What ``csorchestrator-ci`` loads: the data of a release and git, nothing of a recipe, a plan or the engine, and no
package besides csorchestrator. A module more here is a decision."""

import subprocess
import sys

ALLOWED = {
    "csorchestrator",
    "csorchestrator.ci",
    "csorchestrator.ci.archive",
    "csorchestrator.ci.build_tools",
    "csorchestrator.ci.clean_machine",
    "csorchestrator.ci.command_line",
    "csorchestrator.ci.consumer_work",
    "csorchestrator.ci.deployment_work",
    "csorchestrator.ci.mesa",
    "csorchestrator.ci.pinned",
    "csorchestrator.ci.promote_work",
    "csorchestrator.ci.provide_work",
    "csorchestrator.ci.quality_work",
    "csorchestrator.ci.release_notes",
    "csorchestrator.ci.release_work",
    "csorchestrator.ci.smoke",
    "csorchestrator.ci.smoke_work",
    "csorchestrator.ci.software_work",
    "csorchestrator.ci.summary",
    "csorchestrator.ci.system_work",
    "csorchestrator.domain",
    "csorchestrator.domain.configuration",
    "csorchestrator.domain.diagnostic",
    "csorchestrator.domain.key",
    "csorchestrator.domain.package",
    "csorchestrator.domain.platform",
    "csorchestrator.domain.providing",
    "csorchestrator.domain.quality",
    "csorchestrator.domain.release",
    "csorchestrator.domain.result",
    "csorchestrator.domain.scope",
    "csorchestrator.domain.smoke",
    "csorchestrator.domain.system",
    "csorchestrator.domain.workspace",
    "csorchestrator.foundation",
    "csorchestrator.foundation.cancel",
    "csorchestrator.foundation.download",
    "csorchestrator.foundation.git",
    "csorchestrator.foundation.process",
    "csorchestrator.foundation.stream",
    "csorchestrator.foundation.version",
}
LOADED = """
import sys
before = set(sys.modules)
import csorchestrator.ci.command_line
print(*(m for m in set(sys.modules) - before if m.split(".")[0] not in sys.stdlib_module_names))
"""


def test_what_the_command_loads() -> None:
    done = subprocess.run([sys.executable, "-c", LOADED], check=True, capture_output=True, text=True)
    assert set(done.stdout.split()) == ALLOWED
