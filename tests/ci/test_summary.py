"""What a release says on the page of its run."""

from dataclasses import replace

from csorchestrator.ci.summary import release_text
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.package import Package
from csorchestrator.domain.release import (
    Built,
    DeploymentBuilt,
    Expected,
    Manifest,
    PackageBuilt,
    PackageSpec,
    Record,
    Source,
    Where,
)

DEBUG, RELEASE = Configuration("debug"), Configuration("release")
SOURCES = {"fmt": Source("v12", "4b1e9c7d00112233"), "eigen3": Source("a|b", "0123456789abcdef")}


def _record(variant: str, *configurations: Configuration, headers: bool = False) -> Record:
    packages = {"fmt": PackageBuilt("12.1.0", configurations, f"fmt-{variant}.tar.gz", "0")}
    if headers:
        packages["eigen3"] = PackageBuilt("5.0.0", (DEBUG,), "eigen3-linux.tar.gz", "0")
    app = (DeploymentBuilt(RELEASE, f"app-{variant}.tar.gz", "0"),)
    built = Built(Where.GITHUB, "2026-12-14T10:00:00+00:00", "1.0.0", "v1.4.0")
    return Record("libs", "1.2.0", variant, built, SOURCES, packages, {"app": app})


def _manifest() -> Manifest:
    packages = {"fmt": PackageSpec(Package.BINARIES), "eigen3": PackageSpec(Package.HEADERS)}
    variants = ("gcc", "clang")
    expected = Expected("libs", "1.2.0", packages, variants, {"linux": "gcc"}, {}, {"qt": "6.12.0"}, {"app": "fmt"})
    records = {"gcc": _record("gcc", DEBUG, RELEASE, headers=True), "clang": _record("clang", RELEASE)}
    return Manifest(Where.GITHUB, expected, records)


def test_what_a_release_holds() -> None:
    assert (
        release_text(_manifest())
        == """\
## libs 1.2.0

| Package | Version | Source | Contents | Built in |
| --- | --- | --- | --- | --- |
| fmt | 12.1.0 | v12 (4b1e9c7d0011) | debug, release | every variant (2) |
| eigen3 | 5.0.0 | a\\|b (0123456789ab) | headers | linux |

| Deployment | Of | Contents | Built in |
| --- | --- | --- | --- |
| app | fmt | release | every variant (2) |

| Built against | Version |
| --- | --- |
| qt | 6.12.0 |

<details><summary>Variants: 2</summary>

| Variant | csorchestrator | csCMake |
| --- | --- | --- |
| gcc | 1.0.0 | v1.4.0 |
| clang | 1.0.0 | v1.4.0 |

</details>
"""
    )


def test_a_final_says_its_candidate() -> None:
    text = release_text(replace(_manifest(), promoted_from="1.2.0-rc2"))
    assert text.startswith("## libs 1.2.0\n\nPromoted from 1.2.0-rc2.\n\n| Package |")
