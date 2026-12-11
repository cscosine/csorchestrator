"""A release: the expected contents from the recipe, the record of each variant, the manifest merged from them and
its checks, the plain JSON data of each."""

import json
from dataclasses import replace

from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.package import Package, Published
from csorchestrator.domain.release import (
    Built,
    Expected,
    Manifest,
    PackageBuilt,
    Record,
    ReleaseCode,
    Source,
    Where,
    expected_release,
    manifest_data,
    manifest_from_data,
    merge,
    record_data,
    record_from_data,
)

LINUX = "csv1-linux-ubuntu24.04-x64-generic-gcc-default-ninjamulticonfig"
ORIN = "csv1-linux-ubuntu24.04-arm64-orin-gcc-default-ninja"
DEBUG, RELEASE = Configuration("debug"), Configuration("release")
PUBLISHED = (
    Published("eigen3", Package.HEADERS),
    Published("fmt", Package.BINARIES),
    Published("fmt-eigen", Package.HEADERS, ("eigen3", "fmt")),
)


def _expected() -> Expected:
    expected = expected_release("tpbl", "0.2.0", PUBLISHED, (LINUX, ORIN)).value
    assert expected is not None
    return expected


def _record(variant: str, *, fmt: str = "12.2.1", commit: str = "4b1e9c7", changes: bool = False) -> Record:
    headers = "linux"  # a headers package: one archive per system, named by every variant of it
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
            "eigen3": PackageBuilt("5.0.1", (RELEASE,), f"tpbl-0.2.0-eigen3-5.0.1-csv1-{headers}.tar.gz", "e1"),
            "fmt": PackageBuilt(fmt, (DEBUG, RELEASE), f"tpbl-0.2.0-fmt-{fmt}-{variant}.tar.gz", f"f-{variant}"),
            "fmt-eigen": PackageBuilt("1.0.0", (RELEASE,), f"tpbl-0.2.0-fmt-eigen-1.0.0-csv1-{headers}.tar.gz", "fe"),
        },
    )


def _codes(result: object) -> list[ReleaseCode]:
    return [d.code for d in result.diagnostics]  # type: ignore[attr-defined]


def test_the_expected_contents_come_from_the_recipe() -> None:
    expected = _expected()
    assert expected.variants == (LINUX, ORIN)
    assert expected.packages["fmt-eigen"].kind is Package.HEADERS
    assert expected.packages["fmt-eigen"].depends == ("eigen3", "fmt")
    alone = expected_release("tpbl", "0.2.0", PUBLISHED[2:], (LINUX,))
    assert _codes(alone) == [ReleaseCode.UNPUBLISHED_DEPENDENCY] * 2  # its consumers would not find them
    tested = Published("CLI11", Package.HEADERS, test_depends=("Catch2",))
    with_tests = expected_release("tpbl", "0.2.0", (*PUBLISHED, tested), (LINUX,))
    assert _codes(with_tests) == [ReleaseCode.UNPUBLISHED_DEPENDENCY]  # for its tests too
    catch2 = Published("Catch2", Package.BINARIES)
    found = expected_release("tpbl", "0.2.0", (*PUBLISHED, catch2, tested), (LINUX,)).value
    assert found is not None and found.packages["CLI11"].test_depends == ("Catch2",)
    assert found.packages["CLI11"].depends == ()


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


def test_a_headers_archive_is_one_file() -> None:
    orin = _record(ORIN)
    changed = replace(orin, packages={**orin.packages, "eigen3": replace(orin.packages["eigen3"], sha256="other")})
    assert _codes(merge(_expected(), (_record(LINUX), changed), Where.GITHUB)) == [ReleaseCode.ARCHIVE_DIFFERS]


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
    back = manifest_from_data(data).value
    assert isinstance(back, Manifest) and back == manifest


def test_a_file_not_of_the_format() -> None:
    data = manifest_data(merge(_expected(), (_record(LINUX), _record(ORIN)), Where.GITHUB).value)  # type: ignore[arg-type]
    assert _codes(manifest_from_data({**data, "schema": "1.0"})) == [ReleaseCode.SCHEMA]  # e.g. a 0.1.x manifest
    assert _codes(manifest_from_data({**data, "store": "ftp"})) == [ReleaseCode.DATA]
    broken = json.loads(json.dumps(data))
    del broken["variants"][LINUX]["packages"]["fmt"]["sha256"]
    result = manifest_from_data(broken)
    assert _codes(result) == [ReleaseCode.DATA] and "sha256" in result.errors[0].message
    assert _codes(record_from_data([])) == [ReleaseCode.DATA]
