"""Opt-in markers of csorchestrator's tests (the mechanism: the root conftest.py, owned by the project template).

- ``slow``: long tests; ``git``: tests that need a remote git repository (and its token in CI). Both skipped by
  default, run with ``--run=slow`` / ``--run=git`` or ``--run-all`` (as CI does).
- ``usability``: the UIs driven as a developer does, with screenshots to review; ``--run=usability`` only (not
  ``--run-all``: a pass made by hand, its screenshots read by a person).
- ``requires("<tool>", ...)``: tests that need executables; skipped when one is not on PATH, unless ``--run-all``
  (CI: a missing tool is a failure, not a silent skip).
"""

import shutil
from pathlib import Path

import pytest

from csorchestrator.engine.recent import CONFIG_VARIABLE


@pytest.fixture(autouse=True)
def _own_config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer's own files (the recent projects) of each test in its own folder, never the real ones."""
    monkeypatch.setenv(CONFIG_VARIABLE, str(tmp_path / "config"))


def pytest_optin_markers() -> dict[str, str]:
    return {"slow": "slow tests", "git": "needs access to a remote git repository"}


def pytest_manual_markers() -> dict[str, str]:
    return {
        "usability": "the UIs driven as a developer does, at real sizes, with screenshots to review"
        " ($CSORCHESTRATOR_SHOTS: where they go)"
    }


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", 'requires(*tools): needs the executables (e.g. requires("cmake", "ninja"))')


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-all"):
        return
    for item in items:
        for marker in item.iter_markers(name="requires"):
            missing = [tool for tool in marker.args if shutil.which(tool) is None]
            if missing:
                item.add_marker(pytest.mark.skip(reason=f"requires {', '.join(missing)} on PATH"))
