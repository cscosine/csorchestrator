"""Where the usability tests put their screenshots: ``$CSORCHESTRATOR_SHOTS``, else the test's own folder."""

import os
from pathlib import Path

import pytest

SHOTS = "CSORCHESTRATOR_SHOTS"


@pytest.fixture
def shots(tmp_path: Path) -> Path:
    folder = Path(os.environ[SHOTS]) if SHOTS in os.environ else tmp_path / "shots"
    folder.mkdir(parents=True, exist_ok=True)
    return folder
