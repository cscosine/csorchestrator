from pathlib import Path, PurePosixPath

from csorchestrator.api.recipe import Recipe
from csorchestrator.application.presentation import variants_here_lines
from csorchestrator.application.session import Session, SessionCode
from csorchestrator.domain.checkout import Checkout, CheckoutChoice, CheckoutCode, CheckoutMode
from csorchestrator.domain.host import HostPlatform, OffByDefault, Unrunnable
from csorchestrator.domain.plan import Skipped, SkipReason
from csorchestrator.domain.platform import Architecture, ArchitectureVariant, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.profile import AllSteps, Profile, Selection
from csorchestrator.domain.provide_step import ProvideStep
from csorchestrator.domain.providing import ProviderRequest
from csorchestrator.domain.scope import PerVariant
from csorchestrator.domain.step import Step
from csorchestrator.engine.profiles import LOCAL_FILE, ProfilesCode
from csorchestrator.toolbox import cscmake

EVERYTHING = (Selection(target=AllSteps()),)


def _session(tmp_path: Path, local: str = "", profiles: tuple[Profile, ...] = ()) -> Session:
    project = tmp_path / "project"
    project.mkdir()
    (project / LOCAL_FILE).write_text(local, encoding="utf-8")
    steps = tuple(
        Checkout(id=name, url=f"git@github.com:cscosine/{name}.git", ref="main", folder=PurePosixPath(f"src/{name}"))
        for name in ("a", "b", "c", "d")
    )
    session = Session.open(Recipe(name="r", steps=steps, profiles=profiles), project, tmp_path / "ws").value
    assert session is not None
    return session


def _modes(session: Session, profile: str = "all", mode: CheckoutMode | None = None) -> dict[str, str]:
    plan = session.plan(profile, mode).value
    assert plan is not None
    return {e.step.id: e.step.mode.value for e in plan.entries if isinstance(e.step, Checkout)}


def test_the_run_mode_the_profile_then_the_developers_file(tmp_path: Path) -> None:
    profile = Profile(
        name="dev",
        selections=EVERYTHING,
        checkouts=(("b", CheckoutChoice(mode=CheckoutMode.KEEP)), ("c", CheckoutChoice(mode=CheckoutMode.KEEP))),
    )
    session = _session(tmp_path, '[repos.c]\nmode = "reset"\n[repos.d]\nref = "dev"\n', (profile,))
    assert _modes(session) == {"a": "update", "b": "update", "c": "reset", "d": "update"}
    assert _modes(session, "dev", CheckoutMode.UPDATE) == {"a": "update", "b": "keep", "c": "reset", "d": "update"}
    assert _modes(session, "all", CheckoutMode.KEEP) == {"a": "keep", "b": "keep", "c": "reset", "d": "keep"}
    plan = session.plan("all").value
    assert plan is not None and [e.step.ref for e in plan.entries if isinstance(e.step, Checkout)][3] == "dev"


def test_a_local_path_is_relative_to_the_file_and_kept(tmp_path: Path) -> None:
    session = _session(tmp_path, '[repos.a]\npath = "../mine/a"\n')
    plan = session.plan("all", CheckoutMode.RESET).value
    assert plan is not None
    a = plan.entries[0].step
    assert isinstance(a, Checkout) and a.local_path == (tmp_path / "mine" / "a").resolve()
    assert a.mode is CheckoutMode.KEEP and not a.default.destructive


def test_a_choice_for_an_unknown_checkout_fails_the_plan(tmp_path: Path) -> None:
    session = _session(tmp_path, '[repos.typo]\nmode = "keep"\n')
    assert [d.code for d in session.plan("all").errors] == [CheckoutCode.CHOICE_UNKNOWN]


def test_a_wrong_file_does_not_open(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / LOCAL_FILE).write_text("[repos.a]\nwhat = 1\n", encoding="utf-8")
    result = Session.open(Recipe(name="r", steps=()), project, tmp_path / "ws")
    assert [d.code for d in result.errors] == [ProfilesCode.KEY_UNKNOWN]


U22, X64, MULTI = OsVersion.UBUNTU_22_04, Architecture.X64, Generator.NINJA_MULTI_CONFIG
GCC = cscmake.variant(Host.LINUX, U22, X64, Compiler.GCC, MULTI)
CLANG = cscmake.variant(Host.LINUX, U22, X64, Compiler.CLANG, MULTI)
WINDOWS = cscmake.variant(Host.WINDOWS, OsVersion.WINDOWS_10, X64, Compiler.MSVC, Generator.VISUAL_STUDIO_2022)
UBUNTU = HostPlatform(
    host=Host.LINUX,
    os_version=U22,
    architecture=X64,
    compilers=frozenset({Compiler.GCC, Compiler.CLANG}),
    generators=frozenset({MULTI}),
)


def _variants_session(tmp_path: Path, host: HostPlatform | None = UBUNTU) -> Session:
    steps = (Step(id="get"), *(Step(id="build", needs=("get",), scope=PerVariant(v)) for v in (GCC, CLANG, WINDOWS)))
    session = Session.open(Recipe(name="r", steps=steps), tmp_path, tmp_path / "ws", host=host).value
    assert session is not None
    return session


def _skipped(
    session: Session, names: tuple[str, ...] = (), compilers: tuple[Compiler, ...] = ()
) -> dict[str, SkipReason]:
    chosen = session.choose_variants(names, compilers).value if names or compilers else None
    plan = session.plan("all", variants=chosen).value
    assert plan is not None
    return {e.step.key.describe(): e.decision.reason for e in plan.entries if isinstance(e.decision, Skipped)}


def test_a_run_builds_the_variants_of_this_host(tmp_path: Path) -> None:
    session = _variants_session(tmp_path)
    assert session.verdicts() == {GCC: None, CLANG: None, WINDOWS: Unrunnable.HOST}
    assert _skipped(session) == {f"build [{WINDOWS.name}]": SkipReason.NOT_HERE}
    assert _skipped(session, compilers=(Compiler.CLANG,)) == {
        f"build [{GCC.name}]": SkipReason.NOT_CHOSEN,
        f"build [{WINDOWS.name}]": SkipReason.NOT_HERE,
    }
    assert _skipped(session, (GCC.name,))[f"build [{CLANG.name}]"] is SkipReason.NOT_CHOSEN
    assert set(_skipped(session, (GCC.name,), (Compiler.CLANG,))) == {f"build [{WINDOWS.name}]"}  # both: together
    assert not _skipped(_variants_session(tmp_path, host=None))  # no host: every variant


def test_a_variant_chosen_that_does_not_run_here(tmp_path: Path) -> None:
    session = _variants_session(tmp_path)
    chosen: tuple[tuple[tuple[str, ...], tuple[Compiler, ...], SessionCode], ...] = (
        ((WINDOWS.name,), (), SessionCode.VARIANT_NOT_HERE),
        ((), (Compiler.MSVC,), SessionCode.VARIANT_NOT_HERE),
        (("nope",), (), SessionCode.VARIANT_UNKNOWN),
        (("clang",), (), SessionCode.VARIANT_UNKNOWN),  # a compiler is no name of a variant
    )
    for names, compilers, code in chosen:
        assert [d.code for d in session.choose_variants(names, compilers).errors] == [code], (names, compilers)
    assert "another operating system" in session.choose_variants((WINDOWS.name,)).errors[0].message


ORIN_GCC, ORIN_CLANG = cscmake.orin_variants()[:2]  # Ubuntu 22.04
ARM_GCC, ARM_CLANG = (
    cscmake.variant(Host.LINUX, U22, Architecture.ARM64, c, Generator.NINJA) for c in (Compiler.GCC, Compiler.CLANG)
)
JETSON = HostPlatform(
    host=Host.LINUX,
    os_version=U22,
    architecture=Architecture.ARM64,
    architecture_variant=ArchitectureVariant.ORIN,
    compilers=frozenset({Compiler.GCC, Compiler.CLANG}),
    generators=frozenset({Generator.NINJA}),
)


def test_on_an_orin_the_generic_variants_run_when_chosen(tmp_path: Path) -> None:
    variants = (ARM_GCC, ARM_CLANG, ORIN_GCC, ORIN_CLANG)
    steps = tuple(Step(id="build", scope=PerVariant(v)) for v in variants)
    session = Session.open(Recipe(name="r", steps=steps), tmp_path, tmp_path / "ws", host=JETSON).value
    assert session is not None
    off = OffByDefault.MORE_SPECIFIC
    assert session.verdicts() == {ARM_GCC: off, ARM_CLANG: off, ORIN_GCC: None, ORIN_CLANG: None}
    assert _skipped(session) == {f"build [{v.name}]": SkipReason.OFF_BY_DEFAULT for v in (ARM_GCC, ARM_CLANG)}
    assert session.choose_variants((), (Compiler.GCC,)).value == frozenset({ORIN_GCC})  # its variants of the default
    compare = (ARM_GCC.name, ORIN_GCC.name)  # generic and orin side by side
    assert _skipped(session, compare) == {f"build [{v.name}]": SkipReason.NOT_CHOSEN for v in (ARM_CLANG, ORIN_CLANG)}
    lines = variants_here_lines(session.verdicts())
    assert lines[0] == "variants: 2 of 4 run on this host:"
    assert lines[3] == "off by default, run when chosen (--variant):"
    assert lines[4] == f"  {ARM_GCC.name}: off by default: a variant of its family made for this machine runs"


def test_a_providers_release_folder_from_the_developers_file(tmp_path: Path) -> None:
    """Relative to the file; for the run, never for a generated workflow; every one, a provider of the chain's
    too."""
    project = tmp_path / "project"
    project.mkdir()
    elsewhere = tmp_path / "r/csqt6"  # absolute on every platform (Windows: with its drive)
    (project / LOCAL_FILE).write_text(
        '[providers.tpbl]\nfolder = "../tpbl/release/tpbl-1.0.0"\n'
        f'[providers.csqt6]\nfolder = "{elsewhere.as_posix()}"\n',
        encoding="utf-8",
    )
    variant = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
    provide = ProvideStep(
        id="provide",
        scope=PerVariant(variant),
        requests=(ProviderRequest("tpbl", "1.0.0", ("fmt",)),),
        system="linux",
    )
    session = Session.open(Recipe(name="r", steps=(provide,)), project, tmp_path / "ws").value
    assert session is not None
    (chosen,) = session.steps().value or ()
    assert isinstance(chosen, ProvideStep) and chosen.folder("tpbl") == tmp_path / "tpbl/release/tpbl-1.0.0"
    assert chosen.folder("csqt6") == elsewhere  # reached through tpbl
    (generated,) = session.steps(developer=False).value or ()
    assert isinstance(generated, ProvideStep) and generated.folders == ()


def test_a_providers_table_of_the_wrong_shape(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / LOCAL_FILE).write_text('[providers.tpbl]\nfolder = 3\nmirror = "x"\n', encoding="utf-8")
    opened = Session.open(Recipe(name="r", steps=()), project, tmp_path / "ws")
    assert sorted(d.code for d in opened.errors) == [ProfilesCode.KEY_UNKNOWN, ProfilesCode.VALUE_INVALID]
