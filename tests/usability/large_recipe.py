"""A recipe as large as third_party_base_libs' (never run): csCMake and 16 libraries, each a checkout and a csCMake
build in three variants with their long csv1 ids, the builds chained by their dependencies."""

from pathlib import Path, PurePosixPath

from csorchestrator.api.recipe import Recipe
from csorchestrator.application.session import Session
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.cscmake_build import FromCheckout
from csorchestrator.domain.platform import Architecture, Compiler, CompilerVersion, Generator, Host, OsVersion
from csorchestrator.domain.step import Step
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE

VARIANTS = (
    cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA),
    cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.CLANG, Generator.NINJA_MULTI_CONFIG),
    cscmake.variant(
        Host.WINDOWS,
        OsVersion.WINDOWS_10,
        Architecture.X64,
        Compiler.MSVC,
        Generator.VISUAL_STUDIO_2026,
        compiler_version=CompilerVersion.MSVC_2026,
    ),
)
LIBRARIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("zlib", ()),
    ("zstd", ()),
    ("fmt", ()),
    ("eigen3", ()),
    ("fmt-eigen", ("fmt", "eigen3")),
    ("cpptrace", ("zstd",)),
    ("libassert", ("cpptrace",)),
    ("magic_enum", ()),
    ("Catch2", ()),
    ("tl-expected", ()),
    ("tl-optional", ()),
    ("spdlog", ("fmt",)),
    ("nlohmann_json", ()),
    ("libpng", ("zlib",)),
    ("libjpeg-turbo", ()),
    ("tiff", ("zlib", "libjpeg-turbo")),
)
LIBS, BUILDS = frozenset({"libs"}), frozenset({"build"})


def large_recipe() -> Recipe:
    steps: list[Step] = [
        Checkout(id="csCMake", url="file:///nowhere/csCMake.git", ref="v1.4.0", folder=PurePosixPath("csCMake"))
    ]
    for name, _ in LIBRARIES:
        steps.append(
            Checkout(
                id=f"checkout/{name}",
                url=f"file:///nowhere/{name}.git",
                ref="main",
                folder=PurePosixPath("src") / name,
                tags=LIBS,
            )
        )
    for variant in VARIANTS:
        for name, needs in LIBRARIES:
            steps.append(
                cscmake.build(
                    id=f"build/{name}",
                    source=FromCheckout(f"checkout/{name}"),
                    variant=variant,
                    configurations=(DEBUG, RELEASE),
                    cscmake="csCMake",
                    needs=tuple(f"build/{n}" for n in needs),
                    tags=LIBS | BUILDS,
                )
            )
    return Recipe(name="third_party_base_libs", steps=tuple(steps))


def large_session(tmp_path: Path) -> Session:
    project = tmp_path / "large"
    project.mkdir()
    session = Session.open(large_recipe(), project, project / "_csw").value
    assert session is not None
    return session
