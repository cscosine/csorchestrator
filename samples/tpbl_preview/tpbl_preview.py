"""A preview of third_party_base_libs on csorchestrator 1.0, while it is built (deleted when the project moves, S7).

Two chains of its libraries, checked out over SSH from the branch of the forks on csCMake's ``src`` layout
(``feature/csorchestrator-1.0``), with csCMake, and built in this host's variant, each after the libraries it
needs::

    zstd <- cpptrace <- libassert
    eigen3, fmt <- fmt-eigen

Try your own choices in ``samples/tpbl_preview/cs-workspace.local.toml`` (git-ignored), e.g.::

    [repos.fmt]
    mode = "keep"

    csorchestrator --recipe samples/tpbl_preview/tpbl_preview.py --workspace _csw/tpbl_preview run -p checkout
    csorchestrator --recipe samples/tpbl_preview/tpbl_preview.py --workspace _csw/tpbl_preview run   # and builds
    csorchestrator --recipe samples/tpbl_preview/tpbl_preview.py --workspace _csw/tpbl_preview tui   # or gui

The workspace in the top ``_csw``: the linters skip that one only, and the clones hold Python files of their own.
"""

import platform
import sys
from pathlib import PurePosixPath

from csorchestrator.api.recipe import Recipe
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.cscmake_build import FromCheckout
from csorchestrator.domain.platform import Architecture, Compiler, CompilerVersion, Generator, Host, OsVersion
from csorchestrator.domain.profile import Profile, Selection, TagTarget
from csorchestrator.domain.scope import Variant
from csorchestrator.domain.step import Step
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE

BRANCH = "feature/csorchestrator-1.0"
"""The forks on the ``src`` layout: a branch of each until third_party_base_libs moves (S7)."""
CSCMAKE_REF = "v1.4.0-rc1"
"""The first csCMake with the ``src`` layout."""
BOTH = (DEBUG, RELEASE)
LIBRARIES: dict[str, tuple[tuple[Configuration, ...], tuple[str, ...]]] = {  # name: configurations, needs
    "zstd": (BOTH, ()),
    "cpptrace": (BOTH, ("zstd",)),
    "libassert": (BOTH, ("cpptrace",)),
    "eigen3": ((RELEASE,), ()),
    "fmt": (BOTH, ()),
    "fmt-eigen": ((RELEASE,), ("eigen3", "fmt")),
}
CHECKOUT = frozenset({"checkout"})
BUILD = frozenset({"build"})


def host_variant() -> Variant:
    """This host's csCMake variant, guessed as the smoke recipe does (S4 replaces it with the variants a host can
    run): the default compiler and generator of the host."""
    machine = platform.machine().lower()
    architecture = Architecture.ARM64 if machine in ("arm64", "aarch64") else Architecture.X64
    match sys.platform:
        case "darwin":
            major = platform.mac_ver()[0].split(".")[0]
            os_version = OsVersion.MACOS_26 if major == "26" else OsVersion.MACOS_15
            return cscmake.variant(Host.MACOS, os_version, architecture, Compiler.APPLE_CLANG, Generator.NINJA)
        case "win32":
            return cscmake.variant(
                Host.WINDOWS,
                OsVersion.WINDOWS_10,
                architecture,
                Compiler.MSVC,
                Generator.VISUAL_STUDIO_2022,
                compiler_version=CompilerVersion.MSVC_2022,
            )
        case _:
            release = platform.freedesktop_os_release() if hasattr(platform, "freedesktop_os_release") else {}
            known = {v.value: v for v in OsVersion}
            os_version = known.get(f"ubuntu{release.get('VERSION_ID', '')}", OsVersion.UBUNTU_24_04)
            return cscmake.variant(Host.LINUX, os_version, architecture, Compiler.GCC, Generator.NINJA)


def _checkouts() -> tuple[Step, ...]:
    cscmake_checkout = Checkout(
        id="csCMake",
        title=f"csCMake {CSCMAKE_REF}",
        url="git@github.com:cscosine/csCMake.git",
        ref=CSCMAKE_REF,
        folder=PurePosixPath("csCMake"),
        depth=1,
        tags=CHECKOUT,
    )
    libraries = (
        Checkout(
            id=name,
            title=f"{name} {BRANCH}",
            url=f"git@github.com:cscosine/{name}.git",
            ref=BRANCH,
            folder=PurePosixPath("src") / name,
            depth=1,  # its last commit is enough (cs-workspace.local.toml: depth = 0 for all)
            tags=CHECKOUT,
        )
        for name in LIBRARIES
    )
    return (cscmake_checkout, *libraries)


def _builds() -> tuple[Step, ...]:
    variant = host_variant()
    return tuple(
        cscmake.build(
            id=f"build/{name}",
            source=FromCheckout(name),
            variant=variant,
            configurations=configurations,
            cscmake="csCMake",
            needs=tuple(f"build/{n}" for n in needs),
            tags=BUILD,
        )
        for name, (configurations, needs) in LIBRARIES.items()
    )


def create_recipe() -> Recipe:
    return Recipe(
        name="tpbl_preview",
        steps=(*_checkouts(), *_builds()),
        profiles=(
            Profile(
                name="checkout",
                description="the checkouts only",
                selections=(Selection(target=TagTarget("checkout")),),
            ),
        ),
    )
