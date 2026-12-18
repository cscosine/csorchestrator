"""A file of the web at one version, its digest known: downloaded once for each machine, checked each time."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import assert_never

from csorchestrator.ci.archive import file_sha256
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.download import Downloaded, DownloadFailed, NotThere, download
from csorchestrator.foundation.process import Stopped


class Why(Enum):
    NOT_DOWNLOADED = "not downloaded"
    ANOTHER_FILE = "another file"
    STOPPED = "stopped"


@dataclass(frozen=True)
class NotFetched:
    why: Why
    message: str


def fetch_pinned(
    url: str, sha256: str, file: Path, token: CancellationToken, say: Callable[[str], object]
) -> NotFetched | None:
    """``url`` as ``file``, unless it is there already; ``None``: it is there, and the one expected."""
    if file.is_file() and file_sha256(file) == sha256:
        return None
    say(f"downloading {url}")
    match download(url, file, token):
        case Downloaded():
            pass
        case NotThere():
            return NotFetched(Why.NOT_DOWNLOADED, f"nothing at {url}")
        case DownloadFailed(why=why):
            return NotFetched(Why.NOT_DOWNLOADED, f"cannot download {url}: {why}")
        case Stopped():
            return NotFetched(Why.STOPPED, "download stopped on request")
        case other:  # pragma: no cover - every outcome is matched above
            assert_never(other)
    found = file_sha256(file)
    if found != sha256:
        return NotFetched(Why.ANOTHER_FILE, f"{url}: its sha256 is {found}, expected {sha256}")
    return None
