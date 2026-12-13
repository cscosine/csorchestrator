"""A file from a URL (``https``, ``file``), with the standard library only: written whole or not at all, tried again
when the network or the server fails for a moment, stopped by the token at any time."""

import http.client
import os
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.process import Stopped

CHUNK = 1 << 20
TIMEOUT_SECONDS = 30.0
"""Without a byte."""
BACK_OFF_SECONDS = (1.0, 4.0)
"""Before each new try."""


@dataclass(frozen=True)
class Downloaded:
    size: int


@dataclass(frozen=True)
class NotThere:
    """The server has no such file (404)."""

    url: str


@dataclass(frozen=True)
class DownloadFailed:
    url: str
    why: str


Download = Downloaded | NotThere | DownloadFailed | Stopped


def download(
    url: str, target: Path, token: CancellationToken, *, back_off: tuple[float, ...] = BACK_OFF_SECONDS
) -> Download:
    """``url`` into ``target`` (its folder made when missing; replaced when there)."""
    for wait in (*back_off, None):
        found, again = _once(url, target, token)
        if not again or wait is None:
            return found
        if token.sleep(wait):
            return Stopped()
    raise AssertionError("the last try returns")  # pragma: no cover


def _once(url: str, target: Path, token: CancellationToken) -> tuple[Download, bool]:
    """One try, and whether another may do better."""
    if token.cancelled:
        return Stopped(), False
    part: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(url, headers={"User-Agent": "csorchestrator"})  # noqa: S310
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as answer:  # noqa: S310
            handle, name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
            part = Path(name)
            size = 0
            with os.fdopen(handle, "wb") as out:
                while chunk := answer.read(CHUNK):
                    if token.cancelled:
                        return Stopped(), False
                    out.write(chunk)
                    size += len(chunk)
            said = answer.headers.get("Content-Length")
        if said is not None and int(said) != size:  # a connection cut: read() only ends early
            return DownloadFailed(url, f"cut after {size} of {said} bytes"), True
        part.replace(target)
        return Downloaded(size), False
    except urllib.error.HTTPError as e:
        e.close()
        if e.code == HTTPStatus.NOT_FOUND:
            return NotThere(url), False
        again = e.code >= HTTPStatus.INTERNAL_SERVER_ERROR or e.code == HTTPStatus.TOO_MANY_REQUESTS
        return DownloadFailed(url, f"HTTP {e.code} {e.reason}"), again
    except urllib.error.URLError as e:
        if isinstance(e.reason, FileNotFoundError):  # file://
            return NotThere(url), False
        return DownloadFailed(url, str(e.reason)), True
    except (http.client.HTTPException, TimeoutError, ConnectionError) as e:
        return DownloadFailed(url, str(e) or type(e).__name__), True
    except OSError as e:  # the disk
        return DownloadFailed(url, str(e)), False
    finally:
        if part is not None:
            part.unlink(missing_ok=True)  # moved to its place when whole
