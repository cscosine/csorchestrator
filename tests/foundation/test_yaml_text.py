"""The YAML writer: read back as the same data (by PyYAML, which pre-commit brings), plain when it can, quoted when
YAML would read something else, literal blocks for lines; the same data, the same text."""

import pytest

from csorchestrator.foundation.yaml_text import dump

yaml = pytest.importorskip("yaml")

DATA = {
    "name": "tpbl",
    "jobs": {
        "csv1-linux": {
            "runs-on": "ubuntu-22.04",
            "steps": [
                {"uses": "actions/checkout@v6", "with": {"fetch-depth": "0", "path": "src/zstd"}},
                {"name": "build/zstd: cmake --preset x", "shell": "bash", "run": "one\ntwo\n"},
                {"run": "no\nfinal newline"},
                [],
                {},
            ],
        }
    },
    "scalars": ["plain", "3.12", "yes", "On", "null", 1, 2.5, True, False, None, "${{ secrets.X }}", "- dash"],
    "spaces": [" lead", "trail ", "two  spaces", "a # comment", "key: value", ""],
    "weird key!": "é",
}


def test_read_back_as_the_same_data() -> None:
    assert yaml.safe_load(dump(DATA)) == DATA
    assert dump(DATA) == dump(DATA)


def test_plain_when_it_can_quoted_otherwise() -> None:
    text = dump({"a": "src/zstd", "b": "yes", "c": "3.12", "d": "x: y", "e": "${{ matrix.x }}"})
    assert text == 'a: src/zstd\nb: "yes"\nc: "3.12"\nd: "x: y"\ne: "${{ matrix.x }}"\n'


def test_lines_as_a_literal_block() -> None:
    assert dump({"run": "one\ntwo\n"}) == "run: |\n  one\n  two\n"
    assert dump({"steps": [{"run": "a\nb"}]}) == "steps:\n  - run: |-\n      a\n      b\n"


def test_the_on_key_as_github_writes_it() -> None:
    """``on`` stays plain as a key (GitHub's spelling; YAML 1.1 readers take it for true)."""
    assert dump({"on": {"workflow_dispatch": {}}}) == "on:\n  workflow_dispatch: {}\n"


def test_anything_else_is_a_type_error() -> None:
    with pytest.raises(TypeError):
        dump({"a": object()})
