"""The profiles a run can use (B15): csorchestrator's own (``all``), the recipe's, and the developer's own from
``cs-workspace.local.toml`` (git-ignored, next to the project script). The file's structure is TOML's own: each
value is one identifier or a list of them, nothing is parsed out of a string::

    [profiles.dev]
    description = "the libraries I am working on"
    select = [
      { step = "build/csCore", actions = ["build", "install"] },  # actions: else the default one
      { tag = "tests", variants = ["linux-gcc"] },                 # variants: else every one
      { step = "build/csLie", compilers = ["gcc"], configurations = ["debug"] },  # of the variants, of the steps
      { group = "checkout", actions = ["status"] },                # a group of steps (Step.group)
      { all = true, configurations = ["debug"] },                  # steps without configurations: all of them
    ]

    [profiles.dev.repos.csCore]       # a checkout's choices (by step id) in this profile: the keys of [repos]
    mode = "keep"

    [repos.csCore]                    # the developer's choices for a checkout (by step id), whatever the profile
    path = "../csCore"                # their own checkout (relative to this file), used as it is: mode keep
    [repos.csLie]
    ref = "feature/lie-update"        # another branch, tag or commit than the recipe's
    mode = "keep"                     # update, keep or reset
    depth = 0                         # the commits fetched: 0 the full history, 1 the last one

    [providers.third_party_base_libs] # a provider's release from a folder of this machine (a local release)
    folder = "../third_party_base_libs/_csw/release/third_party_base_libs-1.0.0"

Each later slice adds its keys (``downloads``); an unknown key is an error, never
ignored.
"""

import tomllib
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from pathlib import Path
from typing import Any

from csorchestrator.domain.checkout import CheckoutChoice, CheckoutMode, CheckoutSetting
from csorchestrator.domain.configuration import (
    EVERY_CONFIGURATION,
    Configuration,
    ConfigurationFilter,
    OnlyConfigurations,
)
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.platform import Compiler
from csorchestrator.domain.profile import (
    ALL,
    DEFAULT,
    ActionChoice,
    AllSteps,
    GroupTarget,
    NamedActions,
    OnlyCompilers,
    OnlyVariants,
    Profile,
    Selection,
    StepTarget,
    TagTarget,
    Target,
    VariantFilter,
)
from csorchestrator.domain.result import Result

LOCAL_FILE = "cs-workspace.local.toml"
BUILT_IN: tuple[Profile, ...] = (ALL,)


class Table(StrEnum):
    """The tables of the developer's file."""

    PROFILES = "profiles"
    REPOS = "repos"
    PROVIDERS = "providers"


class LocalKey(StrEnum):
    """The keys of the developer's file outside its tables."""

    WORKSPACE = "workspace"
    """Where the workspace really is: ``<project>/_csw`` becomes a link to it (B14)."""


class ProfileKey(StrEnum):
    """The keys of a ``[profiles.<name>]`` table."""

    DESCRIPTION = "description"
    SELECT = "select"
    REPOS = Table.REPOS.value  # a profile's own choices per checkout, as the file's [repos]


class SelectKey(StrEnum):
    """The keys of a selection: one target, then what it runs and where."""

    STEP = "step"
    TAG = "tag"
    GROUP = "group"
    ALL = "all"
    ACTIONS = "actions"
    VARIANTS = "variants"
    COMPILERS = "compilers"
    CONFIGURATIONS = "configurations"


TARGET_KEYS = (SelectKey.STEP, SelectKey.TAG, SelectKey.GROUP, SelectKey.ALL)


class ProviderKey(StrEnum):
    """The keys of ``[providers.<name>]``."""

    FOLDER = "folder"
    """A release folder of this machine (relative to the file): the provider's release read from there."""


class RepoKey(StrEnum):
    """The keys of a checkout's choices, in ``[repos.<id>]`` and ``[profiles.<name>.repos.<id>]`` alike."""

    PATH = CheckoutSetting.PATH.value
    REF = CheckoutSetting.REF.value
    MODE = CheckoutSetting.MODE.value
    DEPTH = CheckoutSetting.DEPTH.value


def _names(keys: type[StrEnum]) -> set[str]:
    return {str(k) for k in keys}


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
    """What ``cs-workspace.local.toml`` holds: the developer's profiles, their choices per checkout, where the
    workspace really is (none: in the project folder)."""

    profiles: tuple[Profile, ...] = ()
    repos: dict[str, CheckoutChoice]
    providers: dict[str, Path] = field(default_factory=dict)
    """A release folder per provider (``[providers.<name>] folder``)."""
    workspace: Path | None = None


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
    return Result.failure([_invalid(where, f"{RepoKey.MODE} is not one of " + ", ".join(modes))])


def _choice(step_id: str, table: Any, folder: Path, where: str) -> Result[CheckoutChoice]:
    """One ``[repos.<id>]`` table; ``path`` is relative to ``folder`` (the file's)."""
    if not isinstance(table, dict):
        return Result.failure([_invalid(where, "not a table")])
    errors = _unknown_keys(table, _names(RepoKey), where)
    local_path = ref = mode = depth = None
    if RepoKey.PATH in table:
        value = table[RepoKey.PATH]
        if isinstance(value, str) and value:
            local_path = (folder / value).resolve()
        else:
            errors.append(_invalid(where, f"{RepoKey.PATH} is not a folder"))
    if RepoKey.REF in table:
        value = table[RepoKey.REF]
        if isinstance(value, str) and value:
            ref = value
        else:
            errors.append(_invalid(where, f"{RepoKey.REF} is not a branch, a tag or a commit id"))
    if RepoKey.MODE in table:
        chosen = _mode(table[RepoKey.MODE], where)
        errors += chosen.errors
        mode = chosen.value
    if RepoKey.DEPTH in table:
        value = table[RepoKey.DEPTH]
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            depth = value
        else:
            errors.append(_invalid(where, f"{RepoKey.DEPTH} is not a number of commits (0: the full history)"))
    if errors:
        return Result.failure(errors)
    return Result.success(CheckoutChoice(local_path=local_path, ref=ref, mode=mode, depth=depth))


def _repos(tables: Any, folder: Path, where: str) -> Result[dict[str, CheckoutChoice]]:
    if not isinstance(tables, dict):
        return Result.failure([_invalid(where, f"{Table.REPOS} is not a table of checkouts")])
    errors: list[Diagnostic] = []
    choices: dict[str, CheckoutChoice] = {}
    for step_id, table in tables.items():
        choice = _choice(step_id, table, folder, f"{where}.{step_id}")
        errors += choice.errors
        if choice.value is not None:
            choices[step_id] = choice.value
    return Result.failure(errors) if errors else Result.success(choices)


_LISTS = {
    SelectKey.ACTIONS: "action",
    SelectKey.VARIANTS: "variant",
    SelectKey.COMPILERS: "compiler",
    SelectKey.CONFIGURATIONS: "configuration",
}
"""The keys of a selection holding a list of names, and what each name is."""


def _strings(value: Any) -> tuple[str, ...] | None:
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(value)
    return None


def _selection(table: Any, where: str) -> Result[Selection]:
    def invalid(message: str, hint: str | None = None) -> Result[Selection]:
        return Result.failure([Diagnostic.error(ProfilesCode.VALUE_INVALID, f"{where}: {message}", hint=hint)])

    if not isinstance(table, dict):
        return invalid("not a table")
    errors = _unknown_keys(table, _names(SelectKey), where)
    if errors:
        return Result.failure(errors)
    targets = [key for key in TARGET_KEYS if key in table]
    if len(targets) != 1:
        return invalid("give one of " + ", ".join(TARGET_KEYS), hint=f'e.g. {SelectKey.STEP} = "build/csCore"')
    target: Target
    match targets[0], table[targets[0]]:
        case SelectKey.STEP, str(step_id):
            target = StepTarget(step_id)
        case SelectKey.TAG, str(tag):
            target = TagTarget(tag)
        case SelectKey.GROUP, str(group):
            target = GroupTarget(group)
        case SelectKey.ALL, True:
            target = AllSteps()
        case key, _:
            return invalid(f"{key} is not " + ("true" if key == SelectKey.ALL else "a string"))

    actions: ActionChoice = DEFAULT
    variants: list[VariantFilter] = []
    configurations: ConfigurationFilter = EVERY_CONFIGURATION
    for key, what in _LISTS.items():
        if key not in table:
            continue
        values = _strings(table[key])
        if not values:
            return invalid(f"{key} is not a list of {what} names")
        match key:
            case SelectKey.ACTIONS:
                actions = NamedActions(values)
            case SelectKey.VARIANTS:
                variants.append(OnlyVariants(frozenset(values)))
            case SelectKey.COMPILERS:
                compilers = {c.value: c for c in Compiler}
                unknown = [v for v in values if v not in compilers]
                if unknown:
                    return invalid(
                        f"{key}: unknown compiler {unknown[0]!r}", hint="the compilers: " + ", ".join(compilers)
                    )
                variants.append(OnlyCompilers(frozenset(compilers[v] for v in values)))
            case SelectKey.CONFIGURATIONS:
                configurations = OnlyConfigurations(frozenset(Configuration(v) for v in values))
    selection = Selection(target=target, actions=actions, variants=tuple(variants), configurations=configurations)
    return Result.success(selection)


def _local_profile(name: str, table: Any, path: Path) -> Result[Profile]:
    where = f"{path.name}, [{Table.PROFILES}.{name}]"
    if not isinstance(table, dict):
        return Result.failure([Diagnostic.error(ProfilesCode.VALUE_INVALID, f"{where}: not a table")])
    errors = _unknown_keys(table, _names(ProfileKey), where)
    description = table.get(ProfileKey.DESCRIPTION, "")
    if not isinstance(description, str):
        errors.append(_invalid(where, f"{ProfileKey.DESCRIPTION} is not a string"))
    tables = table.get(ProfileKey.SELECT, [])
    if not isinstance(tables, list):
        errors.append(_invalid(where, f"{ProfileKey.SELECT} is not a list of tables"))
        tables = []
    selections: list[Selection] = []
    for i, entry in enumerate(tables):
        selection = _selection(entry, f"{where}, {ProfileKey.SELECT} {i + 1}")
        errors += [*selection.errors]
        if selection.value is not None:
            selections.append(selection.value)
    checkouts: tuple[tuple[str, CheckoutChoice], ...] = ()
    if ProfileKey.REPOS in table:
        where_repos = f"{path.name}, [{Table.PROFILES}.{name}.{ProfileKey.REPOS}"
        repos = _repos(table[ProfileKey.REPOS], path.parent, where_repos)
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
            ProfilesCode.KEY_UNKNOWN,
            f"{path.name}: unknown key {key!r}",
            hint="known: " + ", ".join(sorted(_names(Table) | _names(LocalKey))),
        )
        for key in sorted(set(data) - _names(Table) - _names(LocalKey))
    ]
    workspace = None
    if LocalKey.WORKSPACE in data:
        value = data[LocalKey.WORKSPACE]
        if isinstance(value, str) and value:
            workspace = (path.parent / Path(value).expanduser()).resolve()  # relative: to the project folder
        else:
            errors.append(_invalid(path.name, f"{LocalKey.WORKSPACE} is not a folder"))
    profiles: list[Profile] = []
    tables = data.get(Table.PROFILES, {})
    if not isinstance(tables, dict):
        errors.append(_invalid(path.name, f"{Table.PROFILES} is not a table"))
        tables = {}
    for name, table in tables.items():
        loaded = _local_profile(name, table, path)
        errors += [*loaded.errors]
        if loaded.value is not None:
            profiles.append(loaded.value)
    repos = _repos(data.get(Table.REPOS, {}), path.parent, f"{path.name}, [{Table.REPOS}")
    errors += [*repos.errors]
    providers = _providers(data.get(Table.PROVIDERS, {}), path.parent, f"{path.name}, [{Table.PROVIDERS}")
    errors += [*providers.errors]
    if errors or repos.value is None or providers.value is None:
        return Result.failure(errors)
    return Result.success(
        LocalFile(profiles=tuple(profiles), repos=repos.value, providers=providers.value, workspace=workspace)
    )


def _providers(tables: Any, folder: Path, where: str) -> Result[dict[str, Path]]:
    """``[providers.<name>]`` tables: a release folder each, relative to ``folder`` (the file's)."""
    if not isinstance(tables, dict):
        return Result.failure([_invalid(where, f"{Table.PROVIDERS} is not a table of providers")])
    errors: list[Diagnostic] = []
    folders: dict[str, Path] = {}
    for name, table in tables.items():
        here = f"{where}.{name}"
        if not isinstance(table, dict):
            errors.append(_invalid(here, "not a table"))
            continue
        errors += _unknown_keys(table, _names(ProviderKey), here)
        value = table.get(ProviderKey.FOLDER)
        if isinstance(value, str) and value:
            folders[name] = (folder / Path(value).expanduser()).resolve()
        else:
            errors.append(_invalid(here, f"{ProviderKey.FOLDER} is not a folder"))
    return Result.failure(errors) if errors else Result.success(folders)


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
