"""The archives of a release: written, the same bytes for the same files; extracted, nothing outside the folder."""

import gzip
import hashlib
import os
import tarfile
import zipfile
from pathlib import Path, PurePosixPath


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


def extract(archive: Path, target: Path) -> str | None:
    """``archive`` (a zip or a tar.gz) into the folder ``target``; what is wrong with it, else ``None``. ``OSError``: it
    cannot be read or written."""
    try:
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as zipped:
                zipped.extractall(target)  # noqa: S202 - zipfile keeps every member in the folder
            return None
        with tarfile.open(archive) as tar:
            members = tar.getmembers()
            unsafe = next((m.name for m in members if not inside(m)), None)
            if unsafe is not None:
                return f"{archive}: {unsafe!r} would be written outside {target}, or is not a file, a folder or a link"
            tar.extractall(target, members)  # noqa: S202 - every member checked above
    except (tarfile.TarError, zipfile.BadZipFile) as e:
        return f"cannot extract {archive}: {e}"
    return None


def inside(member: tarfile.TarInfo) -> bool:
    """A file, a folder or a link, in the folder it is unpacked into (its link too): what ``tarfile``'s ``data``
    filter allows, which Python 3.11's first releases do not have."""
    if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
        return False
    path = PurePosixPath(member.name)
    if path.is_absolute() or ".." in path.parts:
        return False
    if member.issym():
        target = path.parent / member.linkname
        return not PurePosixPath(member.linkname).is_absolute() and _depth(target) >= 0
    if member.islnk():
        link = PurePosixPath(member.linkname)
        return not link.is_absolute() and ".." not in link.parts
    return True


def _depth(path: PurePosixPath) -> int:
    """How deep ``path`` is under the folder (``..`` going up); negative: outside it."""
    depth = 0
    for part in path.parts:
        depth += -1 if part == ".." else 0 if part == "." else 1
        if depth < 0:
            return depth
    return depth
