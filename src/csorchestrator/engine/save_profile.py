"""Saving a profile into the developer's ``cs-workspace.local.toml`` (decision 7 of S1): appended, the text already
there kept as it is (comments, order, layout); and a profile of that file overwritten, renamed or deleted in place.

Any profile can be saved: its selections (a step, a step in one variant, a tag, a group, every step; with their
actions and variants) and its choices per checkout (path, ref, mode, depth). The new text is read back with the
file's own reader before anything is written, and the file is written whole or not at all: a profile that would not
load is never saved.
"""

import json
import re
from collections.abc import Collection, Sequence
from enum import StrEnum
from pathlib import Path
from typing import TypeVar

from csorchestrator.domain.configuration import AllConfigurations, OnlyConfigurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.profile import (
    AllSteps,
    DefaultAction,
    GroupTarget,
    KeyTarget,
    NamedActions,
    OnlyCompilers,
    OnlyVariants,
    Profile,
    Selection,
    StepTarget,
    TagTarget,
)
from csorchestrator.domain.result import Result
from csorchestrator.engine.profiles import LOCAL_FILE, ProfileKey, RepoKey, SelectKey, Table, parse_local
from csorchestrator.foundation.files import write_text_atomic

T = TypeVar("T")
_NAME = re.compile(r"[A-Za-z0-9_-]+")


class SaveCode(StrEnum):
    NAME = "profile.save.name"
    TAKEN = "profile.save.taken"
    NOT_SAVABLE = "profile.save.not-savable"
    FILE = "profile.save.file"
    NOT_FOUND = "profile.save.not-found"
    WRITTEN_OTHERWISE = "profile.save.written-otherwise"


def save_profile(project: Path, profile: Profile, *, taken: Collection[str], comment: str) -> Result[Path]:
    """Append ``profile`` to the developer's file in ``project``, under ``comment``; ``taken``: the names in use (a
    name is never redefined). The path of the file."""
    if not _NAME.fullmatch(profile.name):
        return _bad_name(profile.name)
    if profile.name in taken:
        return _taken(profile.name)
    text = profile_text(profile)
    if text.value is None:
        return Result.failure(text.diagnostics)
    path = project / LOCAL_FILE
    try:
        before = path.read_text(encoding="utf-8") if path.is_file() else ""
    except (OSError, UnicodeDecodeError) as e:
        return _failure(SaveCode.FILE, f"cannot read {path}: {e}")
    separator = "" if not before else ("\n" if before.endswith("\n") else "\n\n")
    after = f"{before}{separator}# {comment}\n{text.value}"
    parsed = parse_local(after, path)
    if parsed.value is None:  # a bug of this writer, or the file was wrong already: nothing written
        return Result.failure(parsed.diagnostics)
    try:
        write_text_atomic(path, after)
    except OSError as e:
        return _failure(SaveCode.FILE, f"cannot write {path}: {e}")
    return Result.success(path)


def edit_profile(
    project: Path, name: str, profile: Profile | None, *, taken: Collection[str], comment: str
) -> Result[Path]:
    """Replace the developer's profile ``name`` by ``profile`` in place (``profile.name``: the same to overwrite,
    another to rename; ``None``: delete it), its tables found by their headers (``[profiles.<name>]``,
    ``[profiles.<name>.…]``) and the comment lines just above them; the rest of the file kept as it is. ``taken``:
    the names in use besides ``name``. A profile written in another form is refused: edited in the file by hand."""
    if profile is not None:
        if not _NAME.fullmatch(profile.name):
            return _bad_name(profile.name)
        if profile.name != name and profile.name in taken:
            return _taken(profile.name)
    path = project / LOCAL_FILE
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True) if path.is_file() else []
    except (OSError, UnicodeDecodeError) as e:
        return _failure(SaveCode.FILE, f"cannot read {path}: {e}")
    blocks = _blocks(lines, name)
    if not blocks:
        return _failure(
            SaveCode.NOT_FOUND, f"no profile {name!r} in {path}", hint="only the profiles of that file can be changed"
        )
    new: list[str] = []
    if profile is not None:
        text = profile_text(profile)
        if text.value is None:
            return Result.failure(text.diagnostics)
        new = [f"# {comment}\n", *text.value.splitlines(keepends=True), "\n"]
    first, _ = blocks[0]
    kept = [line for i, line in enumerate(lines) if not any(start <= i < end for start, end in blocks)]
    after_lines = kept[:first] + new + kept[first:]
    after = "".join(after_lines).rstrip("\n") + "\n" if any(line.strip() for line in after_lines) else ""
    parsed = parse_local(after, path)
    if parsed.value is None:
        return Result.failure(parsed.diagnostics)
    if (profile is None or profile.name != name) and any(p.name == name for p in parsed.value.profiles):
        return _failure(
            SaveCode.WRITTEN_OTHERWISE,
            f"profile {name!r} is also written in another form in {path}",
            hint="change it in the file",
        )
    try:
        write_text_atomic(path, after)
    except OSError as e:
        return _failure(SaveCode.FILE, f"cannot write {path}: {e}")
    return Result.success(path)


_HEADER = re.compile(rf'^\s*\[\s*{Table.PROFILES}\s*\.\s*(?:"((?:[^"\\]|\\.)*)"|([A-Za-z0-9_-]+))\s*[.\]]')
_ANY_HEADER = re.compile(r"^\s*\[")


def _blocks(lines: list[str], name: str) -> list[tuple[int, int]]:
    """The line ranges ``[start, end)`` of profile ``name``'s tables: each from the comment lines just above its
    header to the comment lines just above the next table not of it (blank lines in between go with it)."""
    owners: list[tuple[int, bool]] = []  # each header: its line, of the profile or not
    for i, line in enumerate(lines):
        if not _ANY_HEADER.match(line):
            continue
        found = _HEADER.match(line)
        owner = None
        if found is not None:
            owner = json.loads(f'"{found.group(1)}"') if found.group(1) is not None else found.group(2)
        owners.append((i, owner == name))

    def above(i: int) -> int:
        while i > 0 and lines[i - 1].lstrip().startswith("#"):
            i -= 1
        return i

    blocks: list[tuple[int, int]] = []
    for n, (at, mine) in enumerate(owners):
        if not mine:
            continue
        end = above(owners[n + 1][0]) if n + 1 < len(owners) else len(lines)
        start = above(at)
        if blocks and blocks[-1][1] >= start:  # the next table of the same profile: one block
            blocks[-1] = (blocks[-1][0], end)
        else:
            blocks.append((start, end))
    return blocks


def profile_text(profile: Profile) -> Result[str]:
    """The TOML of ``profile``: its table, its selections, its choices per checkout."""
    lines = [f"[{Table.PROFILES}.{_key(profile.name)}]"]
    if profile.description:
        lines.append(f"{ProfileKey.DESCRIPTION} = {_string(profile.description)}")
    selections = []
    for selection in profile.selections:
        table = _selection(selection)
        if table is None:
            return _failure(
                SaveCode.NOT_SAVABLE, f"profile {profile.name!r}: {selection.target.describe()} cannot be saved"
            )
        selections.append(table)
    lines.append(
        f"{ProfileKey.SELECT} = [" + "".join(f"\n    {s}," for s in selections) + ("\n]" if selections else "]")
    )
    for step_id, choice in profile.checkouts:
        values = []
        if choice.local_path is not None:
            values.append(f"{RepoKey.PATH} = {_string(choice.local_path.as_posix())}")
        if choice.ref is not None:
            values.append(f"{RepoKey.REF} = {_string(choice.ref)}")
        if choice.mode is not None:
            values.append(f"{RepoKey.MODE} = {_string(choice.mode.value)}")
        if choice.depth is not None:
            values.append(f"{RepoKey.DEPTH} = {choice.depth}")
        if values:
            header = f"[{Table.PROFILES}.{_key(profile.name)}.{ProfileKey.REPOS}.{_key(step_id)}]"
            lines += ["", header, *values]
    return Result.success("\n".join(lines) + "\n")


def _selection(selection: Selection) -> str | None:
    """``{ step = "build", actions = ["install"], variants = ["linux"], configurations = ["debug"] }``; ``None``: a
    target or a filter the file cannot say."""
    fields: list[str] = []
    variants: frozenset[str] = frozenset()
    compilers: frozenset[str] = frozenset()
    for variant_filter in selection.variants:
        match variant_filter:
            case OnlyVariants(names=variant_names):
                variants |= variant_names
            case OnlyCompilers(compilers=more):
                compilers |= {c.value for c in more}
            case _:
                return None
    match selection.target:
        case StepTarget(step_id=step_id):
            fields.append(f"{SelectKey.STEP} = {_string(step_id)}")
        case KeyTarget(key=key):  # one step in one scope: the step, in the variants of its scope
            fields.append(f"{SelectKey.STEP} = {_string(key.id)}")
            variants = variants | {v.name for v in key.scope.variants()}
        case TagTarget(tag=tag):
            fields.append(f"{SelectKey.TAG} = {_string(tag)}")
        case GroupTarget(group=group):
            fields.append(f"{SelectKey.GROUP} = {_string(group)}")
        case AllSteps():
            fields.append(f"{SelectKey.ALL} = true")
        case _:
            return None
    match selection.actions:
        case NamedActions(names=names):
            fields.append(_list(SelectKey.ACTIONS, names))
        case DefaultAction():
            pass
        case _:
            return None
    if variants:
        fields.append(_list(SelectKey.VARIANTS, sorted(variants)))
    if compilers:
        fields.append(_list(SelectKey.COMPILERS, sorted(compilers)))
    match selection.configurations:
        case OnlyConfigurations(configurations=configurations):
            fields.append(_list(SelectKey.CONFIGURATIONS, [c.name for c in sorted(configurations)]))
        case AllConfigurations():
            pass
        case _:
            return None
    return "{ " + ", ".join(fields) + " }"


def _list(key: SelectKey, values: Sequence[str]) -> str:
    """``key = ["a", "b"]``."""
    return f"{key} = [" + ", ".join(_string(v) for v in values) + "]"


def _key(name: str) -> str:
    """A bare TOML key when it can be, else quoted (a step id like ``build/csCore``)."""
    return name if _NAME.fullmatch(name) else _string(name)


def _string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)  # a JSON string is a TOML basic string


def _bad_name(name: str) -> Result[Path]:
    return _failure(SaveCode.NAME, f"profile name {name!r}: letters, digits, '-' and '_' only", hint="e.g. my-debug")


def _taken(name: str) -> Result[Path]:
    return _failure(SaveCode.TAKEN, f"there is already a profile {name!r}", hint="choose another name")


def _failure(code: SaveCode, message: str, hint: str | None = None) -> Result[T]:
    return Result.failure([Diagnostic.error(code, message, hint=hint)])
