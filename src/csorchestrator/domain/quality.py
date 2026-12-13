"""The quality checks of a csCMake build (csCMake's targets ``tidy`` and ``coverage``, its configuration ``Sanitize``):
which there are, where they run, what a build says it supports. csCMake has their presets for its Linux Clang variants
and writes the checks a project's build has in ``cscmake-checks.json``, in the build folder, when it is configured."""

from collections.abc import Sequence
from enum import Enum

from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion, Platform
from csorchestrator.domain.scope import Variant

CHECKS_FILE = "cscmake-checks.json"


class Check(Enum):
    """A quality check, by csCMake's name, in the order they run."""

    TIDY = "tidy"
    """clang-tidy, in the version the project pins (``clang-tidy==<version>`` of its ``pyproject.toml``)."""
    COVERAGE = "coverage"
    """The tests in ``Coverage``: the report, and the project's minimum."""
    SANITIZE = "sanitize"
    """The tests in ``Sanitize``: AddressSanitizer, UndefinedBehaviorSanitizer."""

    @property
    def needs(self) -> str:
        """What a build without it lacks."""
        return {
            Check.TIDY: "no compile database",
            Check.COVERAGE: "no `Coverage` configuration",
            Check.SANITIZE: "no `Sanitize` configuration",
        }[self]


def commands(check: Check, variant: str) -> tuple[tuple[str, ...], ...]:
    """The commands of ``check``, by csCMake's presets, in the source folder of a configured build."""
    build = ("cmake", "--build", "--preset", f"build-{variant}-{check.value}")
    if check is Check.SANITIZE:
        return (build, ("ctest", "--preset", f"test-{variant}-{check.value}"))
    return (build,)


def can_check(platform: Platform | None) -> bool:
    """Whether the checks run in a variant: Linux, Clang, Ninja Multi-Config (one build folder for their
    configurations)."""
    return (
        platform is not None
        and platform.host is Host.LINUX
        and platform.compiler is Compiler.CLANG
        and platform.generator is Generator.NINJA_MULTI_CONFIG
    )


def workflow_variant(variants: Sequence[Variant]) -> Variant | None:
    """The one variant whose job runs the checks in a generated workflow: Ubuntu 24.04 x64, else the first that can;
    ``None``: none can."""
    able = [v for v in variants if can_check(v.platform)]
    for variant in able:
        platform = variant.platform
        if (
            platform is not None
            and platform.os_version is OsVersion.UBUNTU_24_04
            and platform.architecture is Architecture.X64
        ):
            return variant
    return able[0] if able else None
