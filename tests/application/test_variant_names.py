"""The short names of a recipe's variants: the parts that differ, the defaults left out."""

from csorchestrator.application.variant_names import short_variant_names
from tests.usability.large_recipe import VARIANTS


def test_the_parts_that_differ() -> None:
    names = short_variant_names(v.name for v in VARIANTS)
    assert sorted(names.values()) == [
        "linux-ubuntu24.04-clang-ninjamulticonfig",
        "linux-ubuntu24.04-gcc-ninja",
        "windows-v10-msvc-msvc_2026_18-msvc2026",
    ]


def test_kept_whole_when_they_do_not_split_alike_or_would_collide() -> None:
    assert short_variant_names(["debug", "release"]) == {"debug": "debug", "release": "release"}
    assert short_variant_names(["only-one"]) == {"only-one": "only-one"}
    mixed = ["debug", "csv1-linux-x64-gcc"]
    assert short_variant_names(mixed) == {name: name for name in mixed}
    clash = ["a-default-x", "a-generic-x"]  # the part that differs is a default in both
    assert short_variant_names(clash) == {name: name for name in clash}
