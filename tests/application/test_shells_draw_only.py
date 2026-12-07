"""The shells only draw (user, 2026-12-04): every word they show is in ``application.presentation``. A sentence in a
shell is a defect: this test finds the string literals of more than one word in ``gui/`` and ``tui/``, but styles."""

import ast
import re
from pathlib import Path

import csorchestrator.application

SHELLS = Path(csorchestrator.application.__file__).parent
WORDS = re.compile(r"[A-Za-z]{2,}")
SELECTORS = re.compile(r"[#.][\w-]+(, *[#.][\w-]+)*")
STYLE_WORDS = {"bold", "dim", "italic", "underline", "red", "cyan", "green", "yellow", "magenta", "reverse"}


def _docstrings(tree: ast.AST) -> set[int]:
    """Every string standing as a statement: a docstring, of a module, class, function or attribute."""
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
    }


def _is_style(text: str) -> bool:
    """A Rich style (``bold cyan``), a Qt style sheet or Textual CSS (``color: #c0392b; ...``), CSS selectors
    (``#step-ref, #step-path``)."""
    return (
        set(WORDS.findall(text)) <= STYLE_WORDS
        or ":" in text
        and ";" in text
        or "{" in text
        or SELECTORS.fullmatch(text) is not None
    )


def sentences(source: str) -> list[tuple[int, str]]:
    tree = ast.parse(source)
    skip = _docstrings(tree)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            text = node.value
            if len(WORDS.findall(text)) > 1 and " " in text.strip() and not _is_style(text):
                found.append((node.lineno, text))
    return found


def test_the_shells_hold_no_sentence() -> None:
    found = [
        f"{path.relative_to(SHELLS)}:{line}: {text!r}"
        for folder in ("gui", "tui")
        for path in sorted((SHELLS / folder).glob("*.py"))
        for line, text in sentences(path.read_text(encoding="utf-8"))
    ]
    assert found == []


def test_a_sentence_is_found() -> None:
    source = (
        'def f() -> None:\n    """A docstring."""\n    label("run it again")\n    style("bold cyan", "#a, #b")\n'
        'WIDTH = 20\n"""An attribute\'s docstring."""\n'
    )
    assert sentences(source) == [(3, "run it again")]
