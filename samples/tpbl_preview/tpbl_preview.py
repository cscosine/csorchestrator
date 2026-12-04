"""A preview of third_party_base_libs on csorchestrator 1.0, while it is built (deleted when the project moves, S7).

Two chains of its libraries, checked out over SSH at the tags third_party_base_libs builds today, at the same time
(their dependencies are the builds', S2)::

    zstd <- cpptrace <- libassert
    eigen3, fmt <- fmt-eigen

Try your own choices in ``samples/tpbl_preview/cs-workspace.local.toml`` (git-ignored), e.g.::

    [repos.fmt]
    mode = "keep"

    csorchestrator --recipe samples/tpbl_preview/tpbl_preview.py --workspace _csw/tpbl_preview run
    csorchestrator --recipe samples/tpbl_preview/tpbl_preview.py --workspace _csw/tpbl_preview tui   # or gui

The workspace in the top ``_csw``: the linters skip that one only, and the clones hold Python files of their own.
"""

from pathlib import PurePosixPath

from csorchestrator.api.recipe import Recipe
from csorchestrator.domain.checkout import Checkout

LIBRARIES = {  # name: tag
    "zstd": "v1.6.0-cs.1",
    "cpptrace": "v1.0.4-cs.3",
    "libassert": "v2.2.1-cs.2",
    "eigen3": "v5.0.1-cs.2",
    "fmt": "v12.2.1-cs.2",
    "fmt-eigen": "v1.0.1",
}


def create_recipe() -> Recipe:
    return Recipe(
        name="tpbl_preview",
        steps=tuple(
            Checkout(
                id=name,
                title=f"{name} {tag}",
                url=f"git@github.com:cscosine/{name}.git",
                ref=tag,
                folder=PurePosixPath("src") / name,
                depth=1,  # a pinned tag: its last commit is enough (cs-workspace.local.toml: depth = 0 for all)
                tags=frozenset({"checkout"}),
            )
            for name, tag in LIBRARIES.items()
        ),
    )
