"""The profiles a run can use (B15): csorchestrator's own (``all``), the recipe's, and the developer's own from
``cs-workspace.local.toml`` (git-ignored, next to the project script). The file's structure is TOML's own: each
value is one identifier or a list of them, nothing is parsed out of a string::

    [profiles.dev]
    description = "the libraries I am working on"
    select = [
      { step = "build/csCore", actions = ["build", "install"] },  # actions: else the default one
      { tag = "tests", variants = ["debug"] },                     # variants: else every one
      { all = true, variants = ["debug"] },                        # common steps are in every variant
    ]

Each later slice adds its keys (``repos``, ``downloads``, ``compilers``, ``configurations``); an unknown key is an
error, never ignored.
"""

import tomllib
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import Path
from typing import Any

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.profile import (
    ALL,
    DEFAULT,
    EVERY_VARIANT,
    ActionChoice,
    AllSteps,
    NamedActions,
    OnlyVariants,
    Profile,
    Selection,
    StepTarget,
    TagTarget,
    Target,
    VariantFilter,
)
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import Variant

LOCAL_FILE = "cs-workspace.local.toml"
BUILT_IN: tuple[Profile, ...] = (ALL,)
_PROFILE_KEYS = {"description", "select"}
_SELECT_KEYS = {"step", "tag", "all", "actions", "variants"}


class ProfilesCode(StrEnum):
    FILE_INVALID = "local.file.invalid"
    KEY_UNKNOWN = "local.key.unknown"
    VALUE_INVALID = "local.value.invalid"
    PROFILE_DUPLICATE = "profile.duplicate"
    PROFILE_UNKNOWN = "profile.unknown"


class Origin(Enum):
    BUILT_IN = "csorchestrator"
    RECIPE = "the recipe"
    LOCAL = LOCAL_FILE


@dataclass(frozen=True, kw_only=True)
class Available:
    profile: Profile
    origin: Origin


def _strings(value: Any) -> tuple[str, ...] | None:
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(value)
    return None


def _selection(table: Any, where: str) -> Result[Selection]:
    def invalid(message: str, hint: str | None = None) -> Result[Selection]:
        return Result.failure([Diagnostic.error(ProfilesCode.VALUE_INVALID, f"{where}: {message}", hint=hint)])

    if not isinstance(table, dict):
        return invalid("not a table")
    unknown = sorted(set(table) - _SELECT_KEYS)
    if unknown:
        return Result.failure(
            [
                Diagnostic.error(
                    ProfilesCode.KEY_UNKNOWN,
                    f"{where}: unknown key {key!r}",
                    hint="known keys: " + ", ".join(sorted(_SELECT_KEYS)),
                )
                for key in unknown
            ]
        )
    targets = [key for key in ("step", "tag", "all") if key in table]
    if len(targets) != 1:
        return invalid("give one of step, tag, all", hint='e.g. step = "build/csCore"')
    target: Target
    match targets[0], table[targets[0]]:
        case "step", str(step_id):
            target = StepTarget(step_id)
        case "tag", str(tag):
            target = TagTarget(tag)
        case "all", True:
            target = AllSteps()
        case key, _:
            return invalid(f"{key} is not " + ("true" if key == "all" else "a string"))
    actions: ActionChoice = DEFAULT
    if "actions" in table:
        names = _strings(table["actions"])
        if not names:
            return invalid("actions is not a list of action names")
        actions = NamedActions(names)
    variants: VariantFilter = EVERY_VARIANT
    if "variants" in table:
        names = _strings(table["variants"])
        if not names:
            return invalid("variants is not a list of variant names")
        variants = OnlyVariants(frozenset(Variant(n) for n in names))
    return Result.success(Selection(target=target, actions=actions, variants=variants))


def _local_profile(name: str, table: Any, path: Path) -> Result[Profile]:
    where = f"{path.name}, [profiles.{name}]"
    if not isinstance(table, dict):
        return Result.failure([Diagnostic.error(ProfilesCode.VALUE_INVALID, f"{where}: not a table")])
    errors = [
        Diagnostic.error(
            ProfilesCode.KEY_UNKNOWN,
            f"{where}: unknown key {key!r}",
            hint="known keys: " + ", ".join(sorted(_PROFILE_KEYS)),
        )
        for key in sorted(set(table) - _PROFILE_KEYS)
    ]
    description = table.get("description", "")
    if not isinstance(description, str):
        errors.append(Diagnostic.error(ProfilesCode.VALUE_INVALID, f"{where}: description is not a string"))
    tables = table.get("select", [])
    if not isinstance(tables, list):
        errors.append(Diagnostic.error(ProfilesCode.VALUE_INVALID, f"{where}: select is not a list of tables"))
        tables = []
    selections: list[Selection] = []
    for i, entry in enumerate(tables):
        selection = _selection(entry, f"{where}, select {i + 1}")
        errors += [*selection.errors]
        if selection.value is not None:
            selections.append(selection.value)
    if errors:
        return Result.failure(errors)
    profile = Profile(name=name, description=description, selections=tuple(selections))
    return Result.success(profile)


def load_local_profiles(workspace: Path) -> Result[tuple[Profile, ...]]:
    """The developer's profiles; none when the file is not there."""
    path = workspace / LOCAL_FILE
    if not path.is_file():
        return Result.success(())
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        return Result.failure([Diagnostic.error(ProfilesCode.FILE_INVALID, f"cannot read {path}: {e}")])
    errors = [
        Diagnostic.error(ProfilesCode.KEY_UNKNOWN, f"{path.name}: unknown table {key!r}", hint="known: profiles")
        for key in sorted(set(data) - {"profiles"})
    ]
    profiles: list[Profile] = []
    tables = data.get("profiles", {})
    if not isinstance(tables, dict):
        errors.append(Diagnostic.error(ProfilesCode.VALUE_INVALID, f"{path.name}: profiles is not a table"))
        tables = {}
    for name, table in tables.items():
        loaded = _local_profile(name, table, path)
        errors += [*loaded.errors]
        if loaded.value is not None:
            profiles.append(loaded.value)
    return Result.failure(errors) if errors else Result.success(tuple(profiles))


def available_profiles(recipe: tuple[Profile, ...], workspace: Path) -> Result[tuple[Available, ...]]:
    """Every profile a run can use, by origin; a name used twice is an error (nothing silently overrides)."""
    local = load_local_profiles(workspace)
    if local.value is None:
        return Result.failure(local.diagnostics)
    found = [
        *(Available(profile=p, origin=Origin.BUILT_IN) for p in BUILT_IN),
        *(Available(profile=p, origin=Origin.RECIPE) for p in recipe),
        *(Available(profile=p, origin=Origin.LOCAL) for p in local.value),
    ]
    errors: list[Diagnostic] = []
    seen: dict[str, Available] = {}
    for entry in found:
        first = seen.setdefault(entry.profile.name, entry)
        if first is not entry:
            errors.append(
                Diagnostic.error(
                    ProfilesCode.PROFILE_DUPLICATE,
                    f"profile {entry.profile.name!r} of {entry.origin.value} "
                    f"is already defined by {first.origin.value}",
                    hint="rename one of them",
                )
            )
    return Result.failure(errors) if errors else Result.success(tuple(found))


def find_profile(available: tuple[Available, ...], name: str) -> Result[Profile]:
    match = next((a.profile for a in available if a.profile.name == name), None)
    if match is None:
        return Result.failure(
            [
                Diagnostic.error(
                    ProfilesCode.PROFILE_UNKNOWN,
                    f"no profile {name!r}",
                    hint="the profiles: " + ", ".join(a.profile.name for a in available),
                )
            ]
        )
    return Result.success(match)
