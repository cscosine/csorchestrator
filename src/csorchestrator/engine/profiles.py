"""The profiles a run can use (B15): csorchestrator's own (``all``), the recipe's, and the developer's own from
``cs-workspace.local.toml`` (git-ignored, next to the project script). The file's structure is TOML's own: each
value is one identifier or a list of them, nothing is parsed out of a string::

    [profiles.dev]
    description = "the libraries I am working on"
    select = [
      { step = "build/csCore", actions = ["build", "install"] },  # actions: else the default one
      { tag = "tests", variants = ["debug"] },                     # variants: else every one
      { group = "checkout", actions = ["status"] },                # a group of steps (Step.group)
      { all = true, variants = ["debug"] },                        # common steps are in every variant
    ]

    [profiles.dev.repos.csCore]       # a checkout's choices (by step id) in this profile: the keys of [repos]
    mode = "keep"

    [repos.csCore]                    # the developer's choices for a checkout (by step id), whatever the profile
    path = "../csCore"                # their own checkout (relative to this file), used as it is: mode keep
    [repos.csLie]
    ref = "feature/lie-update"        # another branch, tag or commit than the recipe's
    mode = "keep"                     # update, keep or reset
    depth = 0                         # the commits fetched: 0 the full history, 1 the last one

Each later slice adds its keys (``downloads``, ``compilers``, ``configurations``); an unknown key is an error, never
ignored.
"""

import tomllib
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import Path
from typing import Any

from csorchestrator.domain.checkout import CheckoutChoice, CheckoutMode
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.profile import (
    ALL,
    DEFAULT,
    EVERY_VARIANT,
    ActionChoice,
    AllSteps,
    GroupTarget,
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
_PROFILE_KEYS = {"description", "select", "repos"}
_SELECT_KEYS = {"step", "tag", "group", "all", "actions", "variants"}
_REPO_KEYS = {"path", "ref", "mode", "depth"}
_PROFILE_REPO_KEYS = _REPO_KEYS  # a profile can say everything the developer's [repos] says
_TABLES = {"profiles", "repos"}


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


@dataclass(frozen=True, kw_only=True)
class LocalFile:
    """What ``cs-workspace.local.toml`` holds: the developer's profiles, and their choices per checkout."""

    profiles: tuple[Profile, ...] = ()
    repos: dict[str, CheckoutChoice]


def _unknown_keys(table: dict[str, Any], known: set[str], where: str) -> list[Diagnostic]:
    return [
        Diagnostic.error(
            ProfilesCode.KEY_UNKNOWN, f"{where}: unknown key {key!r}", hint="known keys: " + ", ".join(sorted(known))
        )
        for key in sorted(set(table) - known)
    ]


def _invalid(where: str, message: str) -> Diagnostic:
    return Diagnostic.error(ProfilesCode.VALUE_INVALID, f"{where}: {message}")


def _mode(value: Any, where: str) -> Result[CheckoutMode]:
    modes = {m.value: m for m in CheckoutMode}
    if isinstance(value, str) and value in modes:
        return Result.success(modes[value])
    return Result.failure([_invalid(where, "mode is not one of " + ", ".join(modes))])


def _choice(step_id: str, table: Any, folder: Path, known: set[str], where: str) -> Result[CheckoutChoice]:
    """One ``[repos.<id>]`` table; ``path`` is relative to ``folder`` (the file's)."""
    if not isinstance(table, dict):
        return Result.failure([_invalid(where, "not a table")])
    errors = _unknown_keys(table, known, where)
    local_path = ref = mode = depth = None
    if "path" in table:
        if isinstance(table["path"], str) and table["path"]:
            local_path = (folder / table["path"]).resolve()
        else:
            errors.append(_invalid(where, "path is not a folder"))
    if "ref" in table:
        if isinstance(table["ref"], str) and table["ref"]:
            ref = table["ref"]
        else:
            errors.append(_invalid(where, "ref is not a branch, a tag or a commit id"))
    if "mode" in table:
        chosen = _mode(table["mode"], where)
        errors += chosen.errors
        mode = chosen.value
    if "depth" in table:
        if isinstance(table["depth"], int) and not isinstance(table["depth"], bool) and table["depth"] >= 0:
            depth = table["depth"]
        else:
            errors.append(_invalid(where, "depth is not a number of commits (0: the full history)"))
    if errors:
        return Result.failure(errors)
    return Result.success(CheckoutChoice(local_path=local_path, ref=ref, mode=mode, depth=depth))


def _repos(tables: Any, folder: Path, known: set[str], where: str) -> Result[dict[str, CheckoutChoice]]:
    if not isinstance(tables, dict):
        return Result.failure([_invalid(where, "repos is not a table of checkouts")])
    errors: list[Diagnostic] = []
    choices: dict[str, CheckoutChoice] = {}
    for step_id, table in tables.items():
        choice = _choice(step_id, table, folder, known, f"{where}.{step_id}")
        errors += choice.errors
        if choice.value is not None:
            choices[step_id] = choice.value
    return Result.failure(errors) if errors else Result.success(choices)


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
    targets = [key for key in ("step", "tag", "group", "all") if key in table]
    if len(targets) != 1:
        return invalid("give one of step, tag, group, all", hint='e.g. step = "build/csCore"')
    target: Target
    match targets[0], table[targets[0]]:
        case "step", str(step_id):
            target = StepTarget(step_id)
        case "tag", str(tag):
            target = TagTarget(tag)
        case "group", str(group):
            target = GroupTarget(group)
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
    errors = _unknown_keys(table, _PROFILE_KEYS, where)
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
    checkouts: tuple[tuple[str, CheckoutChoice], ...] = ()
    if "repos" in table:
        repos = _repos(table["repos"], path.parent, _PROFILE_REPO_KEYS, f"{path.name}, [profiles.{name}.repos")
        errors += [*repos.errors]
        if repos.value is not None:
            checkouts = tuple(repos.value.items())
    if errors:
        return Result.failure(errors)
    profile = Profile(name=name, description=description, selections=tuple(selections), checkouts=checkouts)
    return Result.success(profile)


def load_local(project: Path) -> Result[LocalFile]:
    """The developer's file; empty when it is not there."""
    path = project / LOCAL_FILE
    if not path.is_file():
        return Result.success(LocalFile(repos={}))
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return Result.failure([Diagnostic.error(ProfilesCode.FILE_INVALID, f"cannot read {path}: {e}")])
    return parse_local(text, path)


def parse_local(text: str, path: Path) -> Result[LocalFile]:
    """The text of the developer's file at ``path`` (its folder: where ``path`` keys start)."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        return Result.failure([Diagnostic.error(ProfilesCode.FILE_INVALID, f"cannot read {path}: {e}")])
    errors = [
        Diagnostic.error(
            ProfilesCode.KEY_UNKNOWN, f"{path.name}: unknown table {key!r}", hint="known: " + ", ".join(sorted(_TABLES))
        )
        for key in sorted(set(data) - _TABLES)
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
    repos = _repos(data.get("repos", {}), path.parent, _REPO_KEYS, f"{path.name}, [repos")
    errors += [*repos.errors]
    if errors or repos.value is None:
        return Result.failure(errors)
    return Result.success(LocalFile(profiles=tuple(profiles), repos=repos.value))


def load_local_profiles(project: Path) -> Result[tuple[Profile, ...]]:
    """The developer's profiles; none when the file is not there."""
    local = load_local(project)
    return Result.failure(local.diagnostics) if local.value is None else Result.success(local.value.profiles)


def available_profiles(recipe: tuple[Profile, ...], project: Path) -> Result[tuple[Available, ...]]:
    """Every profile a run can use, by origin; a name used twice is an error (nothing silently overrides)."""
    local = load_local_profiles(project)
    if local.value is None:
        return Result.failure(local.diagnostics)
    return profiles_by_origin(recipe, local.value)


def profiles_by_origin(recipe: tuple[Profile, ...], local: tuple[Profile, ...]) -> Result[tuple[Available, ...]]:
    found = [
        *(Available(profile=p, origin=Origin.BUILT_IN) for p in BUILT_IN),
        *(Available(profile=p, origin=Origin.RECIPE) for p in recipe),
        *(Available(profile=p, origin=Origin.LOCAL) for p in local),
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
