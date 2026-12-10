"""Short names of a recipe's variants, for the UIs: a csv1 id (``csv1-linux-ubuntu24.04-x64-generic-gcc-default-ninja``)
is too long for a line of a tree, and its parts are mostly the same in every variant of a recipe. Shown: the parts
that differ between them, the defaults left out (``linux-ubuntu24.04-gcc-ninja``,
``windows-v10-msvc-msvc_2026_18-msvc2026``). The full id stays where a variant is described (the details, the
files)."""

from collections.abc import Iterable

SEPARATOR = "-"
DEFAULTS = frozenset({"default", "generic"})
"""A part that says nothing: csCMake's default compiler version, the generic architecture variant."""


def short_variant_names(names: Iterable[str]) -> dict[str, str]:
    """Each name -> its short name; a name kept whole when the names do not split alike (not of as many parts) or when
    two short names would be the same."""
    unique = sorted(set(names))
    if len(unique) < 2:
        return {name: name for name in unique}
    split = [name.split(SEPARATOR) for name in unique]
    if len({len(parts) for parts in split}) != 1:
        return {name: name for name in unique}
    differing = [i for i in range(len(split[0])) if len({parts[i] for parts in split}) > 1]
    short = {
        name: SEPARATOR.join(parts[i] for i in differing if parts[i] not in DEFAULTS) or name
        for name, parts in zip(unique, split, strict=True)
    }
    if len(set(short.values())) != len(short):
        return {name: name for name in unique}
    return short
