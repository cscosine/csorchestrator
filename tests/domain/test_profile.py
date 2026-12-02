import pytest

from csorchestrator.domain.profile import ALL, Selection


@pytest.mark.parametrize(
    ("text", "target", "tag", "actions"),
    [
        ("build/csCore", "build/csCore", None, ()),
        ("build/csCore:build+install", "build/csCore", None, ("build", "install")),
        ("tag:libs", "tag:libs", "libs", ()),
        (" tag:libs:clean ", "tag:libs", "libs", ("clean",)),
    ],
)
def test_parse(text: str, target: str, tag: str | None, actions: tuple[str, ...]) -> None:
    result = Selection.parse(text)
    assert result.ok and result.value is not None
    assert (result.value.target, result.value.tag, result.value.actions) == (target, tag, actions)


@pytest.mark.parametrize("text", ["", ":build", "a:", "a:Build", "a:build+", "a b", "-a"])
def test_parse_refuses(text: str) -> None:
    result = Selection.parse(text)
    assert not result.ok
    assert result.errors[0].code == "profile.selection.invalid"


def test_all_selects_everything() -> None:
    assert ALL.name == "all" and ALL.selections == ()
