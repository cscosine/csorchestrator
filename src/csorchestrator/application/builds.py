"""The builds of a recipe as they are on disk: configured or not (each configuration), installed or not. Read only,
instant: the files csCMake leaves, nothing run."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.cscmake_build import CACHE, CsCMakeBuild
from csorchestrator.domain.step import Step


@dataclass(frozen=True)
class Configured:
    configuration: Configuration
    configured: bool


@dataclass(frozen=True)
class BuildState:
    step: CsCMakeBuild
    configured: tuple[Configured, ...]
    """Each configuration of the step: whether its build folder has a CMake cache."""
    installed: bool
    """Whether the install folder has anything in it."""

    @property
    def on_disk(self) -> str:
        """``configured debug, release, installed``; ``not configured``."""
        configured = [c.configuration.name for c in self.configured if c.configured]
        return (f"configured {', '.join(configured)}" if configured else "not configured") + (
            ", installed" if self.installed else ""
        )

    def lines(self) -> list[str]:
        """The settings of the build, then what is on disk."""
        return [*(f"{name}: {value}" for name, value in self.step.settings()), f"on disk: {self.on_disk}"]


def build_states(steps: Sequence[Step], workspace: Path) -> list[BuildState]:
    states: list[BuildState] = []
    for step in steps:
        if not isinstance(step, CsCMakeBuild):
            continue
        configured = tuple(Configured(c, _has(workspace, step.build_folder(c), CACHE)) for c in step.configurations())
        states.append(BuildState(step=step, configured=configured, installed=_has(workspace, step.install_folder)))
    return states


def _has(workspace: Path, folder: PurePosixPath | None, file: str | None = None) -> bool:
    """Whether ``folder`` has ``file``; without one, anything."""
    if folder is None:
        return False
    path = workspace / folder
    if file is not None:
        return (path / file).is_file()
    return path.is_dir() and any(path.iterdir())
