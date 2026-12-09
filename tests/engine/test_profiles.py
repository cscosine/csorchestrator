from pathlib import Path

import pytest

from csorchestrator.domain.checkout import CheckoutChoice, CheckoutMode
from csorchestrator.domain.configuration import Configuration, OnlyConfigurations
from csorchestrator.domain.platform import Compiler
from csorchestrator.domain.profile import (
    ALL,
    AllSteps,
    GroupTarget,
    NamedActions,
    OnlyCompilers,
    OnlyVariants,
    Profile,
    Selection,
    StepTarget,
    TagTarget,
)
from csorchestrator.engine.profiles import (
    LOCAL_FILE,
    LocalFile,
    Origin,
    ProfilesCode,
    available_profiles,
    find_profile,
    load_local,
    load_local_profiles,
)


def _write(workspace: Path, text: str) -> None:
    (workspace / LOCAL_FILE).write_text(text, encoding="utf-8")


def test_no_local_file_no_local_profiles(tmp_path: Path) -> None:
    assert load_local_profiles(tmp_path).value == ()


def test_local_profiles(tmp_path: Path) -> None:
    _write(
        tmp_path,
        """
[profiles.dev]
description = "two libraries, tests in debug"
select = [
  { step = "build/csCore", actions = ["build", "install"] },
  { tag = "tests", variants = ["debug"] },
  { all = true },
]

[profiles.bare]
""",
    )
    assert load_local_profiles(tmp_path).value == (
        Profile(
            name="dev",
            description="two libraries, tests in debug",
            selections=(
                Selection(target=StepTarget("build/csCore"), actions=NamedActions(("build", "install"))),
                Selection(target=TagTarget("tests"), variants=(OnlyVariants(frozenset({"debug"})),)),
                Selection(target=AllSteps()),
            ),
        ),
        Profile(name="bare"),  # selects nothing: make_plan says so when it is used
    )


def test_the_long_form_is_the_same(tmp_path: Path) -> None:
    _write(tmp_path, '[[profiles.dev.select]]\nstep = "a"\nactions = ["build"]\n')
    long = load_local_profiles(tmp_path).value
    _write(tmp_path, '[profiles.dev]\nselect = [{ step = "a", actions = ["build"] }]\n')
    assert load_local_profiles(tmp_path).value == long


@pytest.mark.parametrize(
    ("text", "codes"),
    [
        ("not toml [", [ProfilesCode.FILE_INVALID]),
        ("[other]\n", [ProfilesCode.KEY_UNKNOWN]),
        ("profiles = 1\n", [ProfilesCode.VALUE_INVALID]),
        ("[profiles]\ndev = 1\n", [ProfilesCode.VALUE_INVALID]),
        ('[profiles.dev]\nrepos = "keep"\n', [ProfilesCode.VALUE_INVALID]),
        ('[profiles.dev.repos.core]\nwhat = "dev"\n', [ProfilesCode.KEY_UNKNOWN]),
        ('[profiles.dev.repos.core]\nmode = "fast"\n', [ProfilesCode.VALUE_INVALID]),
        ("repos = 1\n", [ProfilesCode.VALUE_INVALID]),
        ("[repos]\ncore = 1\n", [ProfilesCode.VALUE_INVALID]),
        ("[repos.core]\nwhat = 1\n", [ProfilesCode.KEY_UNKNOWN]),
        ('[repos.core]\npath = ""\nref = 2\nmode = "fast"\n', [ProfilesCode.VALUE_INVALID] * 3),
        ("[repos.core]\ndepth = -1\n[repos.lie]\ndepth = true\n", [ProfilesCode.VALUE_INVALID] * 2),
        ("[profiles.dev]\ndescription = 2\nselect = 3\n", [ProfilesCode.VALUE_INVALID] * 2),
        ('[profiles.dev]\nvariants = ["debug"]\n', [ProfilesCode.KEY_UNKNOWN]),
        ('[profiles.dev]\nselect = [{ step = "a", variants = "debug" }]\n', [ProfilesCode.VALUE_INVALID]),
        ("[profiles.dev]\nselect = [1]\n", [ProfilesCode.VALUE_INVALID]),
        ('[[profiles.dev.select]]\nstep = "a"\nwhat = 1\n', [ProfilesCode.KEY_UNKNOWN]),
        ('[[profiles.dev.select]]\nstep = "a"\ntag = "b"\n', [ProfilesCode.VALUE_INVALID]),
        ("[[profiles.dev.select]]\nactions = []\n", [ProfilesCode.VALUE_INVALID]),
        ("[[profiles.dev.select]]\nstep = 1\n", [ProfilesCode.VALUE_INVALID]),
        ("[[profiles.dev.select]]\ngroup = 1\n", [ProfilesCode.VALUE_INVALID]),
        ("[[profiles.dev.select]]\nall = false\n", [ProfilesCode.VALUE_INVALID]),
        ('[[profiles.dev.select]]\nstep = "a"\nactions = "build"\n', [ProfilesCode.VALUE_INVALID]),
    ],
)
def test_every_problem_of_the_local_file_is_reported(tmp_path: Path, text: str, codes: list[str]) -> None:
    _write(tmp_path, text)
    result = load_local_profiles(tmp_path)
    assert [d.code for d in result.errors] == codes


def test_the_error_says_where(tmp_path: Path) -> None:
    _write(tmp_path, '[[profiles.dev.select]]\nstep = "a"\n[[profiles.dev.select]]\nall = false\n')
    (error,) = load_local_profiles(tmp_path).errors
    assert error.message == f"{LOCAL_FILE}, [profiles.dev], select 2: all is not true"


def test_available_profiles_by_origin(tmp_path: Path) -> None:
    _write(tmp_path, '[[profiles.mine.select]]\nstep = "a"\n')
    recipe = Profile(name="ci", selections=(Selection(target=StepTarget("a")),))
    available = available_profiles((recipe,), tmp_path).value
    assert available is not None
    assert [(a.profile.name, a.origin) for a in available] == [
        ("all", Origin.BUILT_IN),
        ("ci", Origin.RECIPE),
        ("mine", Origin.LOCAL),
    ]
    assert find_profile(available, "ci").value is recipe
    unknown = find_profile(available, "nope")
    assert [d.code for d in unknown.errors] == [ProfilesCode.PROFILE_UNKNOWN]
    assert unknown.errors[0].hint == "the profiles: all, ci, mine"


def test_a_name_used_twice_is_an_error(tmp_path: Path) -> None:
    _write(tmp_path, '[[profiles.all.select]]\nstep = "a"\n[[profiles.ci.select]]\nstep = "a"\n')
    result = available_profiles((Profile(name="ci"),), tmp_path)
    assert [d.message for d in result.errors] == [
        f"profile 'all' of {LOCAL_FILE} is already defined by csorchestrator",
        f"profile 'ci' of {LOCAL_FILE} is already defined by the recipe",
    ]


def test_an_invalid_local_file_makes_no_profiles(tmp_path: Path) -> None:
    _write(tmp_path, "[other]\n")
    assert available_profiles((), tmp_path).value is None
    assert ALL.name == "all"


def test_the_choices_per_checkout(tmp_path: Path) -> None:
    _write(
        tmp_path,
        '[profiles.dev]\nselect = [{ all = true }]\n[profiles.dev.repos.core]\nmode = "keep"\n'
        '[repos.core]\npath = "../csCore"\n'
        '[repos.lie]\nref = "feature/x"\nmode = "reset"\ndepth = 0\n',
    )
    local = load_local(tmp_path).value
    assert local is not None
    assert local.profiles[0].checkouts == (("core", CheckoutChoice(mode=CheckoutMode.KEEP)),)
    assert local.repos == {
        "core": CheckoutChoice(local_path=(tmp_path / ".." / "csCore").resolve()),
        "lie": CheckoutChoice(ref="feature/x", mode=CheckoutMode.RESET, depth=0),
    }
    assert load_local(tmp_path / "nowhere").value == LocalFile(repos={})  # no file: no choices


def test_a_group_is_selected_as_a_tag(tmp_path: Path) -> None:
    _write(tmp_path, '[[profiles.repos.select]]\ngroup = "checkout"\nactions = ["status"]\n')
    (profile,) = load_local_profiles(tmp_path).value or ()
    (selection,) = profile.selections
    assert selection.target == GroupTarget("checkout") and selection.target.describe() == "group 'checkout'"


def test_compilers_and_configurations_of_a_selection(tmp_path: Path) -> None:
    _write(
        tmp_path,
        """
[profiles.gcc-debug]
select = [
  { step = "b", actions = ["build", "test"], variants = ["v"], compilers = ["gcc"], configurations = ["debug"] },
]
""",
    )
    (profile,) = load_local_profiles(tmp_path).value or ()
    assert profile.selections == (
        Selection(
            target=StepTarget("b"),
            actions=NamedActions(("build", "test")),
            variants=(OnlyVariants(frozenset({"v"})), OnlyCompilers(frozenset({Compiler.GCC}))),
            configurations=OnlyConfigurations(frozenset({Configuration("debug")})),
        ),
    )


def test_an_unknown_compiler_is_an_error(tmp_path: Path) -> None:
    _write(tmp_path, '[profiles.p]\nselect = [{ all = true, compilers = ["tcc"] }]\n')
    (error,) = load_local_profiles(tmp_path).errors
    assert error.code == ProfilesCode.VALUE_INVALID and "unknown compiler 'tcc'" in error.message
    assert error.hint == "the compilers: gcc, clang, appleclang, msvc, msvcclang"


@pytest.mark.parametrize("key", ["compilers", "configurations"])
def test_compilers_and_configurations_are_lists_of_names(tmp_path: Path, key: str) -> None:
    _write(tmp_path, f'[profiles.p]\nselect = [{{ all = true, {key} = "debug" }}]\n')
    assert [d.code for d in load_local_profiles(tmp_path).errors] == [ProfilesCode.VALUE_INVALID]
