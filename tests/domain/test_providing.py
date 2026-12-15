"""The chain of providers (``providing.resolve``), on manifests made in memory: app's recipe uses fw, fw is built
against qt."""

from collections.abc import Callable, Mapping

from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.domain.package import Package, Published
from csorchestrator.domain.platform import Architecture, Compiler, Difference, Generator, Host, OsVersion
from csorchestrator.domain.providing import (
    Choice,
    Picked,
    PickedNote,
    ProviderRequest,
    ProvidingCode,
    Resolution,
    Wanted,
    read_picked,
    resolve,
)
from csorchestrator.domain.release import Built, Manifest, PackageBuilt, Record, Where, expected_release
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import Variant
from csorchestrator.domain.system import (
    NeededSoftware,
    On,
    Scripts,
    SystemNeed,
    SystemPackage,
    SystemSoftware,
)
from csorchestrator.toolbox import cscmake

GCC = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
CLANG = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.CLANG, Generator.NINJA)
RELEASE = Configuration("release")
TRAIL_TO_QT = ("the recipe", "fw 0.1.0 (vis)")


def _manifest(
    project: str,
    version: str,
    published: tuple[Published, ...],
    variants: tuple[Variant, ...],
    providers: Mapping[str, str] = {},  # noqa: B006 - read only
) -> Manifest:
    expected = expected_release(project, version, published, variants, providers).value
    assert expected is not None
    records = {
        v.name: Record(
            project,
            version,
            v.name,
            Built(Where.LOCAL, "2026-12-11T10:00:00Z", "1.0.0"),
            {},
            {
                p.repo: PackageBuilt("1.0", (RELEASE,), f"{project}-{p.repo}-{v.name}.tar.gz", "sha")
                for p in published
                if expected.makes(v.name, p.repo)
            },
        )
        for v in variants
    }
    return Manifest(Where.LOCAL, expected, records)


def _published(manifest: Manifest) -> tuple[Published, ...]:
    return tuple(Published(n, s.kind, s.depends, s.uses) for n, s in manifest.expected.packages.items())


QT = _manifest(
    "qt",
    "6.11.1",
    (Published("qtbase", Package.BINARIES), Published("qt6", Package.BINARIES, ("qtbase",))),
    (GCC,),
)
FW = _manifest(
    "fw",
    "0.1.0",
    (Published("core", Package.BINARIES), Published("vis", Package.BINARIES, ("core",), (("qt", "qt6"),))),
    (GCC, CLANG),
    {"qt": "6.11.1"},
)


def _read(*manifests: Manifest) -> Callable[[str, str], Result[Manifest]]:
    by_release = {(m.project, m.version): m for m in manifests}

    def read(name: str, version: str) -> Result[Manifest]:
        found = by_release.get((name, version))
        if found is None:
            return Result.failure([Diagnostic.error(ProvidingCode.PACKAGE_MISSING, f"no release {name} {version}")])
        return Result.success(found)

    return read


def _step(*requests: ProviderRequest, variant: Variant = CLANG) -> Wanted:
    return Wanted(variant, requests, "linux")


def _resolved(step: Wanted, *manifests: Manifest) -> Resolution:
    result = resolve(step, _read(*manifests))
    assert result.value is not None, result.errors
    return result.value


def _codes(result: Result[Resolution]) -> list[str]:
    return [str(d.code) for d in result.diagnostics]


def test_a_providers_providers_are_reached_with_their_trail() -> None:
    chain = _resolved(_step(ProviderRequest("fw", "0.1.0", ("vis",))), FW, QT)
    fw, qt = chain.providers
    assert fw == Picked("fw", "0.1.0", CLANG.name, Choice.EXACT, ("the recipe",))
    assert qt == Picked("qt", "6.11.1", GCC.name, Choice.AUTOMATIC, TRAIL_TO_QT, (Difference.COMPILER,))
    result = resolve(_step(ProviderRequest("fw", "0.1.0", ("vis",))), _read(FW, QT))
    (picked,) = [d for d in result.diagnostics if d.code is ProvidingCode.PICKED]  # what is not this variant: said
    assert picked.level is Level.INFO and picked.message == qt.describe()
    assert read_picked(qt.describe()) == PickedNote(
        f"qt 6.11.1: {GCC.name}", "the most compatible: another compiler", "the recipe -> fw 0.1.0 (vis)"
    )  # read back into its parts (a recorded run keeps the text)
    assert read_picked("something else") is None
    assert qt.describe() == (
        f"qt 6.11.1: {GCC.name} (the most compatible: another compiler), from the recipe -> fw 0.1.0 (vis)"
    )
    assert [(u.provider, u.name) for u in chain.packages] == [
        ("fw", "vis"),
        ("fw", "core"),
        ("qt", "qt6"),
        ("qt", "qtbase"),
    ]


def test_the_recipe_chooses_the_variant_of_a_provider_it_reaches_through_the_chain() -> None:
    """csqt6's case: its variants are not the consumers'; the recipe declares it for that only."""
    qt = _manifest("qt", "6.11.1", _published(QT), (GCC, CLANG))
    step = _step(
        ProviderRequest("fw", "0.1.0", ("vis",)),
        ProviderRequest("qt", "6.11.1", variants=("csv1-not-built", GCC.name)),
    )
    picked = _resolved(step, FW, qt).providers[1]
    assert (picked.variant, picked.choice, picked.trail) == (GCC.name, Choice.RECIPE, TRAIL_TO_QT)
    assert picked.describe().endswith("(the recipe's choice), from the recipe -> fw 0.1.0 (vis)")
    none_built = _step(ProviderRequest("fw", "0.1.0", ("vis",)), ProviderRequest("qt", "6.11.1", variants=("x",)))
    assert _codes(resolve(none_built, _read(FW, qt))) == [ProvidingCode.VARIANT_MISSING]


def test_one_version_of_a_provider() -> None:
    """The recipe's against the chain's, and two paths against each other: each error names both."""
    declared = _step(ProviderRequest("fw", "0.1.0", ("vis",)), ProviderRequest("qt", "6.10.0"))
    result = resolve(declared, _read(FW, QT))
    assert _codes(result) == [ProvidingCode.VERSION_CLASH]
    assert (
        result.errors[0].message == "qt 6.10.0 declared by the recipe, and qt 6.11.1 from the recipe -> fw 0.1.0 (vis)"
    )
    plot = _manifest(
        "plot", "2.0.0", (Published("plot", Package.BINARIES, (), (("qt", "qt6"),)),), (CLANG,), {"qt": "6.10.0"}
    )
    two_paths = _step(ProviderRequest("fw", "0.1.0", ("vis",)), ProviderRequest("plot", "2.0.0", ("plot",)))
    result = resolve(two_paths, _read(FW, QT, plot))
    assert _codes(result) == [ProvidingCode.VERSION_CLASH]
    assert "qt 6.11.1 from the recipe -> fw 0.1.0 (vis), and qt 6.10.0 from" in result.errors[0].message


def test_a_package_reached_by_several_paths_once() -> None:
    step = _step(ProviderRequest("fw", "0.1.0", ("vis", "core")), ProviderRequest("qt", "6.11.1", ("qt6",)))
    chain = _resolved(step, FW, QT)
    names = [u.name for u in chain.packages]
    assert sorted(names) == ["core", "qt6", "qtbase", "vis"] and len(names) == 4
    assert chain.providers[1].trail == ("the recipe",)  # breadth first: the shortest trail


def test_what_the_packages_taken_need_of_the_system() -> None:
    """Through the chain, each once, of the packages taken only, by the compiler of the consumer, not the package's."""
    qt = _manifest(
        "qt",
        "6.11.1",
        (
            Published("qt6", Package.BINARIES, system=(SystemNeed(("libxcb-cursor0", "libomp-dev")),)),
            Published("tools", Package.BINARIES, system=(SystemNeed(("gperf",)),)),
        ),
        (GCC,),
    )
    core = Published("core", Package.BINARIES, system=(SystemNeed(("libomp-dev",), On(compiler=Compiler.CLANG)),))
    vis = Published("vis", Package.BINARIES, ("core",), (("qt", "qt6"),))
    fw = _manifest("fw", "0.1.0", (core, vis), (GCC,), {"qt": "6.11.1"})
    request = ProviderRequest("fw", "0.1.0", ("vis",))
    clang = _resolved(_step(request), fw, qt).system  # built with gcc, used with clang
    assert clang.apt == (
        SystemPackage("libomp-dev", "core of fw 0.1.0"),
        SystemPackage("libxcb-cursor0", "qt6 of qt 6.11.1"),
    )
    gcc = _resolved(_step(request, variant=GCC), fw, qt).system
    assert [p.describe() for p in gcc.apt] == ["libxcb-cursor0 (qt6 of qt 6.11.1)", "libomp-dev (qt6 of qt 6.11.1)"]


def test_the_software_the_packages_taken_need() -> None:
    """Through the chain too, with the scripts of the consumer's system."""
    linux = Scripts("true", "x")
    cuda = SystemSoftware("CUDA", "13.3.1", linux=linux, windows=Scripts("exit 0", "y"))
    other = SystemSoftware("tool", "1", windows=Scripts("exit 0", "y"))
    qt = _manifest(
        "qt", "6.11.1", (Published("qt6", Package.BINARIES, system=(SystemNeed(software=(cuda, other)),)),), (GCC,)
    )
    core = Published("core", Package.BINARIES)
    vis = Published("vis", Package.BINARIES, ("core",), (("qt", "qt6"),))
    fw = _manifest("fw", "0.1.0", (core, vis), (GCC,), {"qt": "6.11.1"})
    needed = _resolved(_step(ProviderRequest("fw", "0.1.0", ("vis",))), fw, qt).system
    assert needed.software == (NeededSoftware("CUDA", "13.3.1", Host.LINUX, linux, "qt6 of qt 6.11.1"),)


def test_one_package_name_in_two_providers() -> None:
    other = _manifest("other", "1.0.0", (Published("core", Package.BINARIES),), (CLANG,))
    step = _step(ProviderRequest("fw", "0.1.0", ("core",)), ProviderRequest("other", "1.0.0", ("core",)))
    result = resolve(step, _read(FW, other))
    assert _codes(result) == [ProvidingCode.PACKAGE_TWICE] and "of fw and of other" in result.errors[0].message


def test_every_problem_at_once_and_a_provider_nothing_reaches() -> None:
    step = _step(ProviderRequest("fw", "0.1.0", ("vis", "nothere")), ProviderRequest("gone", "1.0.0", ("x",)))
    result = resolve(step, _read(FW))  # qt's manifest is not there
    assert _codes(result) == [
        ProvidingCode.PACKAGE_UNKNOWN,
        ProvidingCode.PACKAGE_MISSING,
        ProvidingCode.PACKAGE_MISSING,
    ]
    assert result.errors[2].message == "no release qt 6.11.1 (from the recipe -> fw 0.1.0 (vis))"  # who asked
    unused = resolve(_step(ProviderRequest("fw", "0.1.0", ("core",)), ProviderRequest("qt", "6.11.1")), _read(FW))
    assert unused.ok and _codes(unused) == [ProvidingCode.NOT_REACHED]  # declared; only vis uses it
