"""What the assessor of a smoke test is given (``toolbox.smoke.Assessor``)::

from csorchestrator.ci.smoke import SmokeRun

def solved(run: SmokeRun) -> list[str]:
    return [] if (run.out / "result.json").is_file() else ["result.json not written"]
"""

from dataclasses import dataclass
from pathlib import Path

from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.platform import Host


@dataclass(frozen=True, kw_only=True)
class SmokeRun:
    """A run of the program, in one configuration. ``output``: its standard output and error, together;
    ``folder``: the deployment; ``files``: the project's files it required; ``out``: the folder it was started in, with
    what it wrote. The folders are gone after the assessor."""

    system: Host
    configuration: Configuration
    exit_code: int
    output: str
    folder: Path
    files: Path
    out: Path
