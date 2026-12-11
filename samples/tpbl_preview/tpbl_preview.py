"""A preview of third_party_base_libs on csorchestrator 1.0, while it is built (deleted when the project moves, S7).

Written with the project API (``api.project``). Two chains of its libraries, checked out over SSH from the branch
of the forks on csCMake's ``src`` layout (``feature/csorchestrator-1.0``), with csCMake, and built in csCMake's
default variants (a run keeps those of this host), each after the libraries it needs::

    zstd <- cpptrace <- libassert
    eigen3, fmt <- fmt-eigen

Try your own choices in ``samples/tpbl_preview/cs-workspace.local.toml`` (git-ignored), e.g.::

    [repos.fmt]
    mode = "keep"

    csorchestrator --recipe samples/tpbl_preview/tpbl_preview.py --workspace _csw/tpbl_preview run -p checkout
    csorchestrator --recipe samples/tpbl_preview/tpbl_preview.py --workspace _csw/tpbl_preview run   # builds, releases
    csorchestrator --recipe samples/tpbl_preview/tpbl_preview.py --workspace _csw/tpbl_preview run -p checkout-build
    csorchestrator --recipe samples/tpbl_preview/tpbl_preview.py --workspace _csw/tpbl_preview run -p build
    csorchestrator --recipe samples/tpbl_preview/tpbl_preview.py --workspace _csw/tpbl_preview tui   # or gui
    csorchestrator --recipe samples/tpbl_preview/tpbl_preview.py --workspace _csw/tpbl_preview run -p release

Each part alone or together: ``-p checkout-build`` no release, ``-p build`` the builds only. The release in
``_csw/tpbl_preview/release/tpbl_preview-<version>`` (``-p release`` makes it again from the installs).

The workspace in the top ``_csw``: the linters skip that one only, and the clones hold Python files of their own.
"""

from csorchestrator.api.project import Project, ProjectTag
from csorchestrator.api.recipe import Recipe
from csorchestrator.domain.package import Package
from csorchestrator.domain.profile import Profile, Selection, TagTarget
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE, CsCMake

BRANCH = "feature/csorchestrator-1.0"
"""The forks on the ``src`` layout: a branch of each until third_party_base_libs moves (S7)."""
GIT = "git@github.com:cscosine"
VERSION = "0.0.0-preview"
"""Of its releases, made in the workspace (`release/<variant>`): a preview, never published."""
CSCMAKE_REF = "v1.4.0-rc3"
"""The first csCMake with csCMake in ``<workspace>/src/csCMake`` (its ``src`` layout)."""


def create_recipe() -> Recipe:
    p = Project(
        "tpbl_preview",
        variants=cscmake.default_variants(),  # a run keeps those of this host
        git=GIT,
        depth=1,  # the last commit is enough (cs-workspace.local.toml: depth = 0 for all)
        version=VERSION,
    )
    p.repo("csCMake", ref=CSCMAKE_REF)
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
    checkout_build = Profile(
        name="checkout-build",
        description="the checkouts and the builds, no release",
        selections=(
            Selection(target=TagTarget(ProjectTag.CHECKOUT)),
            Selection(target=TagTarget(ProjectTag.BUILD)),
        ),
    )
    build_only = Profile(
        name="build",
        description="the builds only, of the sources as they are",
        selections=(Selection(target=TagTarget(ProjectTag.BUILD)),),
    )
    release_only = Profile(
        name="release",
        description="the packages, each variant's part and the release, from what is installed",
        selections=(Selection(target=TagTarget(ProjectTag.RELEASE)),),
    )
    return p.recipe(profiles=(checkout_only, checkout_build, build_only, release_only))
