from csorchestrator.domain.scope import COMMON, PerVariant, Variant


def test_scopes_describe_themselves() -> None:
    assert COMMON.describe() == "common to every variant"
    linux = PerVariant(Variant("linux-gcc-release"))
    assert linux.describe() == "variant linux-gcc-release"
    assert linux == PerVariant(Variant("linux-gcc-release")) and linux.describe() != COMMON.describe()
