"""Mesa for a Windows runner: its archive checked, the two libraries taken out of it."""

import ctypes
import shutil
import sys
from pathlib import Path

import pytest

from csorchestrator.ci import mesa
from csorchestrator.ci.archive import file_sha256
from csorchestrator.ci.mesa import MesaCode, fetch
from csorchestrator.foundation.cancel import CancellationToken


def test_another_archive_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    other = tmp_path / "other.7z"
    other.write_text("another")
    monkeypatch.setattr(mesa, "URL", other.as_uri())
    (error,) = fetch(CancellationToken(), print, tmp_path / "mesa").errors
    assert error.code is MesaCode.ARCHIVE and "its sha256 is" in error.message

    monkeypatch.setattr(mesa, "URL", (tmp_path / "none.7z").as_uri())
    (error,) = fetch(CancellationToken(), print, tmp_path / "mesa").errors
    assert error.code is MesaCode.DOWNLOAD


def test_what_cannot_be_extracted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The archive there already is not downloaded again."""
    folder = tmp_path / "mesa"
    folder.mkdir()
    (folder / "mesa.7z").write_text("not an archive")
    monkeypatch.setattr(mesa, "SHA256", file_sha256(folder / "mesa.7z"))
    monkeypatch.setattr(mesa, "URL", (tmp_path / "none").as_uri())
    (error,) = fetch(CancellationToken(), print, folder).errors
    assert error.code is MesaCode.ARCHIVE  # no 7z, or its exit code


@pytest.mark.slow
@pytest.mark.git  # the network
@pytest.mark.skipif(sys.platform != "win32" and shutil.which("7z") is None, reason="needs 7z")
@pytest.mark.skipif(sys.platform == "darwin", reason="one system for the download beside Windows is enough")
def test_the_libraries_of_mesa(tmp_path: Path) -> None:
    said: list[str] = []
    for _ in range(2):
        assert fetch(CancellationToken(), said.append, tmp_path).value == tmp_path
    assert len([line for line in said if line.startswith("downloading")]) == 1
    assert all((tmp_path / name).stat().st_size for name in (mesa.OPENGL, mesa.GALLIUM))
    if sys.platform == "win32":  # these two are enough: it loads
        assert ctypes.WinDLL(str(tmp_path / mesa.OPENGL)).wglGetProcAddress
