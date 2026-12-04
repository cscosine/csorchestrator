"""Saving a profile into the developer's ``cs-workspace.local.toml`` (decision 7 of S1): appended, the text already
there kept as it is (comments, order, layout).

Any profile can be saved: its selections (a step, a step in one variant, a tag, a group, every step; with their
actions and variants) and its choices per checkout (path, ref, mode, depth). The new text is read back with the
file's own reader before anything is written, and the file is written whole or not at all: a profile that would not
load is never saved.
"""

import json
import re
from collections.abc import Collection
from enum import StrEnum
from pathlib import Path
from typing import TypeVar

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.profile import (
    AllSteps,
    DefaultAction,
    GroupTarget,
    KeyTarget,
    NamedActions,
    OnlyVariants,
    Profile,
    Selection,
    StepTarget,
    TagTarget,
)
from csorchestrator.domain.result import Result
from csorchestrator.engine.profiles import LOCAL_FILE, parse_local
from csorchestrator.foundation.files import write_text_atomic

T = TypeVar("T")
_NAME = re.compile(r"[A-Za-z0-9_-]+")


class SaveCode(StrEnum):
    NAME = "profile.save.name"
    TAKEN = "profile.save.taken"
    NOT_SAVABLE = "profile.save.not-savable"
    FILE = "profile.save.file"


def save_profile(project: Path, profile: Profile, *, taken: Collection[str], comment: str) -> Result[Path]:
    """Append ``profile`` to the developer's file in ``project``, under ``comment``; ``taken``: the names in use (a
    name is never redefined). The path of the file."""
    if not _NAME.fullmatch(profile.name):
        return _failure(
            SaveCode.NAME, f"profile name {profile.name!r}: letters, digits, '-' and '_' only", hint="e.g. my-debug"
        )
    if profile.name in taken:
        return _failure(SaveCode.TAKEN, f"there is already a profile {profile.name!r}", hint="choose another name")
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


def profile_text(profile: Profile) -> Result[str]:
    """The TOML of ``profile``: its table, its selections, its choices per checkout."""
    lines = [f"[profiles.{_key(profile.name)}]"]
    if profile.description:
        lines.append(f"description = {_string(profile.description)}")
    selections = []
    for selection in profile.selections:
        table = _selection(selection)
        if table is None:
            return _failure(
                SaveCode.NOT_SAVABLE, f"profile {profile.name!r}: {selection.target.describe()} cannot be saved"
            )
        selections.append(table)
    lines.append("select = [" + "".join(f"\n    {s}," for s in selections) + ("\n]" if selections else "]"))
    for step_id, choice in profile.checkouts:
        values = []
        if choice.local_path is not None:
            values.append(f"path = {_string(choice.local_path.as_posix())}")
        if choice.ref is not None:
            values.append(f"ref = {_string(choice.ref)}")
        if choice.mode is not None:
            values.append(f"mode = {_string(choice.mode.value)}")
        if choice.depth is not None:
            values.append(f"depth = {choice.depth}")
        if values:
            lines += ["", f"[profiles.{_key(profile.name)}.repos.{_key(step_id)}]", *values]
    return Result.success("\n".join(lines) + "\n")


def _selection(selection: Selection) -> str | None:
    """``{ step = "build", actions = ["install"], variants = ["debug"] }``; ``None``: a target the file cannot say."""
    fields: list[str] = []
    variants = selection.variants.named() if isinstance(selection.variants, OnlyVariants) else frozenset()
    match selection.target:
        case StepTarget(step_id=step_id):
            fields.append(f"step = {_string(step_id)}")
        case KeyTarget(key=key):  # one step in one scope: the step, in the variants of its scope
            fields.append(f"step = {_string(key.id)}")
            variants = variants | key.scope.variants()
        case TagTarget(tag=tag):
            fields.append(f"tag = {_string(tag)}")
        case GroupTarget(group=group):
            fields.append(f"group = {_string(group)}")
        case AllSteps():
            fields.append("all = true")
        case _:
            return None
    match selection.actions:
        case NamedActions(names=names):
            fields.append("actions = [" + ", ".join(_string(n) for n in names) + "]")
        case DefaultAction():
            pass
        case _:
            return None
    if variants:
        fields.append("variants = [" + ", ".join(_string(v.name) for v in sorted(variants, key=lambda v: v.name)) + "]")
    return "{ " + ", ".join(fields) + " }"


def _key(name: str) -> str:
    """A bare TOML key when it can be, else quoted (a step id like ``build/csCore``)."""
    return name if _NAME.fullmatch(name) else _string(name)


def _string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)  # a JSON string is a TOML basic string


def _failure(code: SaveCode, message: str, hint: str | None = None) -> Result[T]:
    return Result.failure([Diagnostic.error(code, message, hint=hint)])
