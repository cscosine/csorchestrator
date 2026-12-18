"""A release: the expected contents from the recipe, the record of each variant, the manifest merged from them and
its checks, the plain JSON data of each."""

import json
from dataclasses import replace
from typing import Any

from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.package import Deployment, Package, Published
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.release import (
    Built,
    DeploymentBuilt,
    Expected,
    Manifest,
    PackageBuilt,
    Record,
    ReleaseCode,
    Source,
    Where,
    expected_data,
    expected_from_data,
    expected_release,
    manifest_data,
    manifest_from_data,
    merge,
    package_data,
    package_file_name,
    package_from_data,
    record_data,
    record_from_data,
)
from csorchestrator.domain.system import On, Scripts, SystemNeed, SystemSoftware, needed_by
from csorchestrator.toolbox import cscmake

LINUX_VARIANT = cscmake.variant(
    Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA_MULTI_CONFIG
)
ORIN_VARIANT = cscmake.orin_variants()[2]
LINUX, ORIN = LINUX_VARIANT.name, ORIN_VARIANT.name
DEBUG, RELEASE = Configuration("debug"), Configuration("release")
PUBLISHED = (
    Published("eigen3", Package.HEADERS),
    Published("fmt", Package.BINARIES),
    Published("fmt-eigen", Package.HEADERS, ("eigen3", "fmt"), (("csqt6", "qt6"),)),
)
PROVIDERS = {"csqt6": "6.11.1"}


def _expected() -> Expected:
    expected = expected_release("tpbl", "0.2.0", PUBLISHED, (LINUX_VARIANT, ORIN_VARIANT), PROVIDERS).value
    assert expected is not None
    return expected


def _record(variant: str, *, fmt: str = "12.2.1", commit: str = "4b1e9c7", changes: bool = False) -> Record:
    headers = {  # a headers package: one archive per system, made by its first variant (LINUX)
        "eigen3": PackageBuilt("5.0.1", (RELEASE,), "tpbl-0.2.0-eigen3-5.0.1-linux.tar.gz", "e1"),
        "fmt-eigen": PackageBuilt("1.0.0", (RELEASE,), "tpbl-0.2.0-fmt-eigen-1.0.0-linux.tar.gz", "fe"),
    }
    return Record(
        project="tpbl",
        version="0.2.0",
        variant=variant,
        built=Built(Where.GITHUB, "2026-12-12T09:14:02Z", "1.0.0", "v1.4.0-rc2"),
        sources={
            "fmt": Source("v12.2.1", commit, changes),
            "eigen3": Source("5.0.1", "aa01"),
            "fmt-eigen": Source("main", "bb02"),
        },
        packages={
            "fmt": PackageBuilt(fmt, (DEBUG, RELEASE), f"tpbl-0.2.0-fmt-{fmt}-{variant}.tar.gz", f"f-{variant}"),
            **(headers if variant == LINUX else {}),
        },
    )


def _codes(result: object) -> list[ReleaseCode]:
    return [d.code for d in result.diagnostics]  # type: ignore[attr-defined]


def test_the_expected_contents_come_from_the_recipe() -> None:
    expected = _expected()
    assert expected.variants == (LINUX, ORIN)
    assert expected.packages["fmt-eigen"].kind is Package.HEADERS
    assert expected.packages["fmt-eigen"].depends == ("eigen3", "fmt")
    assert expected.packages["fmt-eigen"].uses == (("csqt6", "qt6"),)
    assert expected.providers == PROVIDERS
    assert expected.platforms == {LINUX: LINUX_VARIANT.platform, ORIN: ORIN_VARIANT.platform}
    assert expected.headers_from == {"linux": LINUX}  # the system's first variant
    mac = cscmake.variant(Host.MACOS, OsVersion.MACOS_15, Architecture.ARM64, Compiler.APPLE_CLANG, Generator.XCODE)
    two = expected_release("tpbl", "0.2.0", PUBLISHED, (ORIN_VARIANT, mac, LINUX_VARIANT), {}).value
    assert two is not None and two.headers_from == {"linux": ORIN, "macos": mac.name}
    assert two.makes(ORIN, "eigen3") and not two.makes(LINUX, "eigen3") and two.makes(LINUX, "fmt")
    alone = expected_release("tpbl", "0.2.0", PUBLISHED[2:], (LINUX_VARIANT,), {})
    assert _codes(alone) == [ReleaseCode.UNPUBLISHED_DEPENDENCY] * 2  # its consumers would not find them


def test_the_records_merged_into_the_manifest() -> None:
    merged = merge(_expected(), (_record(ORIN), _record(LINUX)), Where.GITHUB)
    assert merged.ok and not merged.diagnostics
    manifest = merged.value
    assert manifest is not None and list(manifest.variants) == [LINUX, ORIN]  # in the recipe's order
    assert manifest.file_name == "tpbl-0.2.0.csOrchestratorManifest" and not manifest.missing


def test_a_missing_variant_fails_unless_partial() -> None:
    assert _codes(merge(_expected(), (_record(LINUX),), Where.GITHUB)) == [ReleaseCode.VARIANT_MISSING]
    partial = merge(_expected(), (_record(LINUX),), Where.GITHUB, partial=True)
    assert partial.ok and partial.value is not None and partial.value.missing == (ORIN,)
    assert ORIN in partial.warnings[0].message


def test_a_variant_built_later_is_merged_into_the_manifest() -> None:
    first = merge(_expected(), (_record(LINUX),), Where.GITHUB, partial=True).value
    assert first is not None
    later = merge(_expected(), (_record(ORIN),), Where.GITHUB, previous=first)  # e.g. built on the board
    assert later.ok and later.value is not None and list(later.value.variants) == [LINUX, ORIN]


def test_the_records_of_another_release_or_variant() -> None:
    other = replace(_record(LINUX), version="0.1.9")
    unknown = replace(_record(LINUX), variant="csv1-windows-v10-x64-generic-msvc-default-msvc2022")
    result = merge(_expected(), (other, unknown, _record(ORIN), _record(ORIN)), Where.LOCAL, partial=True)
    assert _codes(result)[:3] == [ReleaseCode.OTHER_RELEASE, ReleaseCode.VARIANT_UNEXPECTED, ReleaseCode.VARIANT_TWICE]


def test_every_package_in_every_variant() -> None:
    record = _record(LINUX)
    missing = replace(record, packages={k: v for k, v in record.packages.items() if k != "fmt"})
    extra = replace(_record(ORIN), packages={**record.packages, "spdlog": record.packages["fmt"]})
    result = merge(_expected(), (missing, extra), Where.LOCAL)
    assert ReleaseCode.PACKAGE_MISSING in _codes(result) and ReleaseCode.PACKAGE_UNEXPECTED in _codes(result)


def test_one_version_and_one_commit_across_the_variants() -> None:
    result = merge(_expected(), (_record(LINUX), _record(ORIN, fmt="12.3.0", commit="77aa")), Where.GITHUB)
    assert set(_codes(result)) == {ReleaseCode.VERSION_DIFFERS, ReleaseCode.COMMIT_DIFFERS}
    versions = next(d.message for d in result.errors if d.code is ReleaseCode.VERSION_DIFFERS)
    assert versions == f"fmt is of several versions: 12.2.1 in {LINUX}; 12.3.0 in {ORIN}"


def test_a_headers_package_from_its_systems_first_variant_only() -> None:
    linux, orin = _record(LINUX), _record(ORIN)
    without = replace(linux, packages={k: v for k, v in linux.packages.items() if k != "eigen3"})
    extra = replace(orin, packages={**orin.packages, "eigen3": linux.packages["eigen3"]})
    assert _codes(merge(_expected(), (without, extra), Where.GITHUB)) == [
        ReleaseCode.PACKAGE_MISSING,
        ReleaseCode.PACKAGE_UNEXPECTED,
    ]


def test_local_changes_are_a_local_release_only() -> None:
    records = (_record(LINUX, changes=True), _record(ORIN, changes=True))
    assert merge(_expected(), records, Where.LOCAL).ok
    assert set(_codes(merge(_expected(), records, Where.GITHUB))) == {ReleaseCode.LOCAL_CHANGES}


def test_the_archives_present_and_unchanged() -> None:
    records = (_record(LINUX), _record(ORIN))
    sums = {p.archive: p.sha256 for r in records for p in r.packages.values()}
    assert merge(_expected(), records, Where.LOCAL, sha256_of=sums.get).ok
    fmt_linux = records[0].packages["fmt"].archive
    gone = {**sums, fmt_linux: "tampered"}
    del gone[records[1].packages["fmt"].archive]
    assert sorted(_codes(merge(_expected(), records, Where.LOCAL, sha256_of=gone.get))) == sorted(
        [ReleaseCode.ARCHIVE_CHANGED, ReleaseCode.ARCHIVE_MISSING]
    )


def test_the_json_data_round_trip() -> None:
    record = _record(LINUX)
    data = json.loads(json.dumps(record_data(record)))
    assert data["schema"] == "csorchestrator-record/1" and data["packages"]["fmt"]["configurations"] == [
        "debug",
        "release",
    ]
    assert record_from_data(data).value == record
    manifest = merge(_expected(), (_record(LINUX), _record(ORIN)), Where.GITHUB).value
    assert manifest is not None
    data = json.loads(json.dumps(manifest_data(manifest)))
    assert "variant" not in data["variants"][LINUX] and data["expected_variants"] == [LINUX, ORIN]  # once, as its key
    assert data["platforms"][ORIN]["architecture_variant"] == "orin" and data["providers"] == PROVIDERS
    assert data["packages"]["fmt-eigen"]["uses"] == [{"provider": "csqt6", "package": "qt6"}]
    back = manifest_from_data(data).value
    assert isinstance(back, Manifest) and back == manifest


def test_what_a_package_needs_of_the_system_is_in_the_manifest() -> None:
    """Said only where there is something; a name apt-get would read as another command is refused."""
    needs = (SystemNeed(("libomp-dev",), On(compiler=Compiler.CLANG)), SystemNeed(("libgl1-mesa-dev", "g++")))
    core = Published("core", Package.BINARIES, system=needs)
    expected = expected_release("fw", "1.0.0", (core, Published("lie", Package.BINARIES)), (LINUX_VARIANT,), {}).value
    assert expected is not None
    data = json.loads(json.dumps(expected_data(expected)))
    assert data["packages"]["core"]["system"] == [
        {"apt": ["libomp-dev"], "when": {"compiler": ["clang"]}},
        {"apt": ["libgl1-mesa-dev", "g++"]},
    ]
    assert "system" not in data["packages"]["lie"]
    assert expected_from_data(data).value == expected
    for wrong in ("vim-", "-y", "a b", "a;b", ""):
        data["packages"]["core"]["system"] = [{"apt": [wrong]}]
        assert _codes(expected_from_data(data)) == [ReleaseCode.DATA]
    for when in ({"gpu": ["cuda"]}, {"compiler": ["icc"]}, {"compiler": "clang"}):  # not known: not for everyone
        data["packages"]["core"]["system"] = [{"apt": ["zlib1g"], "when": when}]
        assert _codes(expected_from_data(data)) == [ReleaseCode.DATA]


def test_the_builds_something_is_for() -> None:
    """Every field said, each by one of its values."""
    old_or_new = (OsVersion.UBUNTU_22_04, OsVersion.UBUNTU_26_04)
    both = On(compiler=Compiler.CLANG, os_version=old_or_new)
    found = {
        (compiler, version)
        for compiler in (Compiler.GCC, Compiler.CLANG)
        for version in (OsVersion.UBUNTU_22_04, OsVersion.UBUNTU_24_04, OsVersion.UBUNTU_26_04)
        if needed_by(
            [SystemNeed(("x",), both)],
            cscmake.variant(Host.LINUX, version, Architecture.X64, compiler, Generator.NINJA).platform,
            "app",
        )
    }
    assert found == {(Compiler.CLANG, v) for v in old_or_new}
    assert On(compiler=Compiler.CLANG) == On(compiler=(Compiler.CLANG,))
    mac = cscmake.variant(Host.MACOS, OsVersion.MACOS_15, Architecture.ARM64, Compiler.APPLE_CLANG, Generator.XCODE)
    assert not needed_by([SystemNeed(("x",))], mac.platform, "app")  # apt is Ubuntu's


CUDA = SystemSoftware(
    "CUDA", "13.3.1", linux=Scripts("a=1\n\ntest $a = 1\n", "sudo x"), windows=Scripts("Test-Path x", "y")
)


def test_the_software_a_package_needs_is_in_the_manifest() -> None:
    """Its scripts as lines, of every system; one this csorchestrator cannot run is refused."""
    needs = (SystemNeed(("g++",), software=(CUDA,)), SystemNeed(when=On(compiler=Compiler.CLANG), software=(CUDA,)))
    core = Published("core", Package.BINARIES, system=needs)
    expected = expected_release("fw", "1.0.0", (core,), (LINUX_VARIANT,), {}).value
    assert expected is not None
    data = json.loads(json.dumps(expected_data(expected)))
    first, second = data["packages"]["core"]["system"]
    assert first["apt"] == ["g++"] and "apt" not in second
    (said,) = first["software"]
    assert said["scripts"]["linux"] == {"check": ["a=1", "", "test $a = 1"], "install": ["sudo x"]}
    read = expected_from_data(data).value
    assert read is not None and [n.when for n in read.packages["core"].system] == [n.when for n in needs]
    assert expected_data(read) == expected_data(expected)
    mistakes: tuple[dict[str, object], ...] = (
        {"name": "../x"},
        {"version": "1 2"},
        {"scripts": {}},
        {"scripts": {"linux": {"check": ["x"]}}},
        {"scripts": {"linux": {"check": "x", "install": "y"}}},
        {"scripts": {"linux": {"check": [" "], "install": ["y"]}}},
        {"scripts": {"beos": {"check": ["x"], "install": ["y"]}}},
    )
    for wrong in mistakes:
        data["packages"]["core"]["system"] = [{"software": [{**said, **wrong}]}]
        assert _codes(expected_from_data(data)) == [ReleaseCode.DATA], wrong
    data["packages"]["core"]["system"] = [{"software": "CUDA"}]
    assert _codes(expected_from_data(data)) == [ReleaseCode.DATA]


def test_a_packages_file_beside_its_archive() -> None:
    built = _record(LINUX).packages["fmt"]
    data = json.loads(json.dumps(package_data("fmt", built)))
    assert data["schema"] == "csorchestrator-package/1" and package_from_data(data).value == ("fmt", built)
    assert _codes(package_from_data({**data, "schema": "csorchestrator-record/1"})) == [ReleaseCode.SCHEMA]
    assert package_file_name("p-1.0-fmt-12.1-linux.tar.gz") == "p-1.0-fmt-12.1-linux.csOrchestratorPackage"
    assert _record(LINUX).file_name == f"tpbl-0.2.0-{LINUX}.csOrchestratorManifestPart"


def test_a_file_not_of_the_format() -> None:
    data = manifest_data(merge(_expected(), (_record(LINUX), _record(ORIN)), Where.GITHUB).value)  # type: ignore[arg-type]
    assert _codes(manifest_from_data({**data, "schema": "1.0"})) == [ReleaseCode.SCHEMA]  # e.g. a 0.1.x manifest
    assert _codes(manifest_from_data({**data, "store": "ftp"})) == [ReleaseCode.DATA]
    broken = json.loads(json.dumps(data))
    del broken["variants"][LINUX]["packages"]["fmt"]["sha256"]
    result = manifest_from_data(broken)
    assert _codes(result) == [ReleaseCode.DATA] and "sha256" in result.errors[0].message
    assert _codes(record_from_data([])) == [ReleaseCode.DATA]


def test_a_deployment_in_every_variant_and_in_the_manifest() -> None:
    expected = expected_release(
        "tpbl", "0.2.0", PUBLISHED, (LINUX_VARIANT, ORIN_VARIANT), PROVIDERS, (Deployment("app", "viewer"),)
    ).value
    assert expected is not None and expected.deployments == {"viewer-app": "viewer"}

    def record(variant: str) -> Record:
        return replace(
            _record(variant), deployments={"viewer-app": (DeploymentBuilt(RELEASE, f"app-{variant}.zip", "s"),)}
        )

    merged = merge(expected, (record(LINUX), record(ORIN)), Where.GITHUB, sha256_of=lambda _: None)
    assert {d.code for d in merged.errors} == {ReleaseCode.ARCHIVE_MISSING}
    assert any(f"app-{ORIN}.zip" in d.message for d in merged.errors)  # checked as the packages' archives
    manifest = merge(expected, (record(LINUX), record(ORIN)), Where.GITHUB).value
    assert manifest is not None
    assert manifest_from_data(json.loads(json.dumps(manifest_data(manifest)))).value == manifest

    without = merge(expected, (record(LINUX), _record(ORIN)), Where.GITHUB)
    assert _codes(without) == [ReleaseCode.DEPLOYMENT_MISSING] and "app of viewer" in without.errors[0].message
    assert _codes(merge(_expected(), (record(LINUX), _record(ORIN)), Where.GITHUB)) == [
        ReleaseCode.DEPLOYMENT_UNEXPECTED
    ]


def _newer() -> dict[str, Any]:
    """The data of a release of two variants, the first (it makes the headers of its system) on an Ubuntu not known
    here."""
    manifest = merge(_expected(), (_record(LINUX), _record(ORIN)), Where.GITHUB).value
    assert manifest is not None
    data: dict[str, Any] = json.loads(json.dumps(manifest_data(manifest)))
    data["platforms"][LINUX]["os_version"] = "ubuntu28.04"
    return data


def test_a_variant_of_a_platform_not_known_here() -> None:
    """The others are read; its record stays (the headers are its), with no platform: none of ours is matched to it."""
    data = _newer()
    read = manifest_from_data(data).value
    assert read is not None and read.not_known == (f"{LINUX} (ubuntu28.04)",)
    assert list(read.expected.platforms) == [ORIN] and list(read.variants) == [LINUX, ORIN]
    assert read.expected.headers_from["linux"] == LINUX
    data["platforms"][LINUX]["os_version"] = 28  # wrong, not new
    assert _codes(manifest_from_data(data)) == [ReleaseCode.DATA]


def test_a_condition_on_a_platform_not_known_here() -> None:
    """It holds for no build here; one on other platforms too still holds for those."""
    data = _newer()
    scripts = {"check": ["x"], "install": ["y"]}
    data["packages"]["fmt"]["system"] = [
        {"apt": ["only-there"], "when": {"os_version": ["ubuntu28.04"]}},
        {"brew": ["only-there"], "when": {"os_version": ["ubuntu28.04"]}},
        {"apt": ["both"], "when": {"os_version": ["ubuntu24.04", "ubuntu28.04"]}},
        {"software": [{"name": "A", "version": "1", "scripts": {"beos": scripts}}]},
        {"software": [{"name": "B", "version": "1", "scripts": {"beos": scripts, "linux": scripts}}]},
    ]
    read = manifest_from_data(data).value
    assert read is not None
    both, software = read.expected.packages["fmt"].system
    assert both == SystemNeed(("both",), On(os_version=OsVersion.UBUNTU_24_04))
    assert [s.name for s in software.software] == ["B"] and software.software[0].linux is not None
    assert read.not_known[1:] == (*["what fmt needs on ubuntu28.04"] * 3, *["what fmt needs on beos"] * 2)


def test_a_kind_of_system_need_not_known_is_refused() -> None:
    """Ignored, it would be missing and nothing would say it."""
    data = _newer()
    for need in ({"apt": ["libomp-dev"], "brew": ["libomp"]}, {"brew": ["libomp"]}):
        data["packages"]["fmt"]["system"] = [need]
        (problem,) = manifest_from_data(data).errors
        assert problem.code == ReleaseCode.DATA
        assert "fmt needs something this csorchestrator does not know, 'brew'" in problem.message
        assert problem.message.endswith("update csorchestrator")


def test_the_address_of_a_source() -> None:
    """Not in the releases made before it was recorded."""
    record = replace(_record(LINUX), sources={"qt6": Source("v6", "4b1e9c7", url="https://github.com/qt/qt5")})
    data = json.loads(json.dumps(record_data(record)))
    assert data["sources"]["qt6"]["url"] == "https://github.com/qt/qt5" and record_from_data(data).value == record
    del data["sources"]["qt6"]["url"]
    before = record_from_data(data).value
    assert before is not None and before.sources["qt6"] == Source("v6", "4b1e9c7")
