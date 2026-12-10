"""A preview of third_party_base_libs on csorchestrator 1.0, while it is built (deleted when the project moves, S7).

Written with the project API (``api.project``). Two chains of its libraries, checked out over SSH from the branch
of the forks on csCMake's ``src`` layout (``feature/csorchestrator-1.0``), with csCMake, and built in this host's
variant, each after the libraries it needs::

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

from csorchestrator.api.project import Project, ProjectTag
from csorchestrator.api.recipe import Recipe
from csorchestrator.domain.package import Package
from csorchestrator.domain.platform import Architecture, Compiler, CompilerVersion, Generator, Host, OsVersion
from csorchestrator.domain.profile import Profile, Selection, TagTarget
from csorchestrator.domain.scope import Variant
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE, CsCMake

BRANCH = "feature/csorchestrator-1.0"
"""The forks on the ``src`` layout: a branch of each until third_party_base_libs moves (S7)."""
GIT = "git@github.com:cscosine"
CSCMAKE_REF = "v1.4.0-rc1"
"""The first csCMake with the ``src`` layout."""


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


def create_recipe() -> Recipe:
    p = Project(
        "tpbl_preview",
        variants=(host_variant(),),
        git=GIT,
        depth=1,  # the last commit is enough (cs-workspace.local.toml: depth = 0 for all)
    )
    p.repo("csCMake", ref=CSCMAKE_REF, folder=cscmake.FOLDER)
    zstd = p.repo("zstd", ref=BRANCH).build(CsCMake(DEBUG, RELEASE)).publish()
    cpptrace = p.repo("cpptrace", ref=BRANCH).build(CsCMake(DEBUG, RELEASE)).depends_on(zstd).publish()
    p.repo("libassert", ref=BRANCH).build(CsCMake(DEBUG, RELEASE)).depends_on(cpptrace).publish()
    eigen = p.repo("eigen3", ref=BRANCH).build(CsCMake(RELEASE)).publish(Package.HEADERS)
    fmt = p.repo("fmt", ref=BRANCH).build(CsCMake(DEBUG, RELEASE)).publish()
    p.repo("fmt-eigen", ref=BRANCH).build(CsCMake(RELEASE)).depends_on(eigen, fmt).publish(Package.HEADERS)
    checkout_only = Profile(
        name="checkout",
        description="the checkouts only",
        selections=(Selection(target=TagTarget(ProjectTag.CHECKOUT)),),
    )
    return p.recipe(profiles=(checkout_only,))
