"""The archives of a release: the same bytes for the same files."""

import gzip
import hashlib
import os
import tarfile
from pathlib import Path


def _entries(folder: Path) -> list[Path]:
    """Every file, folder and link under ``folder``, links to folders not followed, sorted by their relative path."""
    found: list[Path] = []
    for root, dirs, files in os.walk(folder):
        found += [Path(root) / name for name in (*dirs, *files)]
    return sorted(found, key=lambda p: p.relative_to(folder).as_posix())


def write_archive(folder: Path, archive: Path, top: str | None = None) -> None:
    """``folder``'s contents as a tar.gz (under ``top/``, when given), the same bytes for the same files: sorted,
    no times, no owners, modes 0755 / 0644 (executable or not), gzip without a name or a time."""
    prefix = f"{top}/" if top is not None else ""
    with (
        archive.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as zipped,
        tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as tar,
    ):
        for path in _entries(folder):
            info = tar.gettarinfo(str(path), arcname=prefix + path.relative_to(folder).as_posix())
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mode = 0o755 if info.isdir() or info.mode & 0o111 else 0o644
            if info.isfile():
                with path.open("rb") as content:
                    tar.addfile(info, content)
            else:
                tar.addfile(info)


def file_sha256(path: Path) -> str:
    with path.open("rb") as content:
        return hashlib.file_digest(content, "sha256").hexdigest()
