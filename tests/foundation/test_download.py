"""A download from a server on this machine: whole or not at all, tried again, stopped."""

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.download import Downloaded, DownloadFailed, NotThere, download
from csorchestrator.foundation.process import Stopped

CONTENT = b"an archive" * 1000
NOW = (0.0, 0.0)


class _Server(BaseHTTPRequestHandler):
    asked: list[str] = []

    def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
        self.asked.append(self.path)
        tries = self.asked.count(self.path)
        if self.path == "/moved":  # as GitHub, to where the assets are
            self.send_response(302)
            self.send_header("Location", "/file")
            self.end_headers()
            return
        code = {"/missing": 404, "/private": 403, "/down": 503}.get(self.path, 503 if self.path == "/busy" else 200)
        if self.path == "/busy" and tries > 1:
            code = 200
        self.send_response(code)
        self.send_header("Content-Length", str(len(CONTENT)))
        self.end_headers()
        self.wfile.write(CONTENT[:100] if self.path == "/cut" else CONTENT)

    def log_message(self, format: str, *args: object) -> None:
        """Quiet."""


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    _Server.asked = []
    running = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    thread = threading.Thread(target=running.serve_forever)
    thread.start()
    yield f"http://127.0.0.1:{running.server_address[1]}"
    running.shutdown()
    running.server_close()
    thread.join()


@pytest.mark.parametrize(("path", "tries"), [("/file", 1), ("/moved", 1), ("/busy", 2)])
def test_a_file_is_there_whole(server: str, tmp_path: Path, path: str, tries: int) -> None:
    target = tmp_path / "new" / "file"
    assert download(server + path, target, CancellationToken(), back_off=NOW) == Downloaded(len(CONTENT))
    assert target.read_bytes() == CONTENT and [p.name for p in target.parent.iterdir()] == ["file"]
    assert _Server.asked.count(path) == tries


@pytest.mark.parametrize(("path", "why", "tries"), [("/private", "403", 1), ("/down", "503", 3), ("/cut", "cut", 3)])
def test_a_failure_leaves_what_was_there(server: str, tmp_path: Path, path: str, why: str, tries: int) -> None:
    target = tmp_path / "file"
    target.write_bytes(b"before")
    found = download(server + path, target, CancellationToken(), back_off=NOW)
    assert isinstance(found, DownloadFailed) and why in found.why
    assert target.read_bytes() == b"before" and [p.name for p in tmp_path.iterdir()] == ["file"]
    assert _Server.asked.count(path) == tries


def test_no_such_file_and_a_stop(server: str, tmp_path: Path) -> None:
    missing = server + "/missing"
    assert download(missing, tmp_path / "f", CancellationToken(), back_off=NOW) == NotThere(missing)
    local = (tmp_path / "nothere").as_uri()
    assert download(local, tmp_path / "f", CancellationToken(), back_off=NOW) == NotThere(local)
    stopped = CancellationToken()
    stopped.cancel()
    assert isinstance(download(server + "/file", tmp_path / "f", stopped), Stopped)
    assert list(tmp_path.iterdir()) == []
