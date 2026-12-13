"""Providers (plan S3d, S3e): the releases of other projects a recipe builds against, and theirs.

For a variant of a recipe (``Wanted``): every provider of the chain (the recipe's, then theirs, recursively)
resolved whole (``resolve``), then the packages the recipe's repositories name, and those they are built against,
unpacked into ``<workspace>/libs/<variant>/<package>``, where csCMake's ``CMAKE_PREFIX_PATH`` finds them.

- One version per provider: the recipe's and every path's to it the same, else an error naming both trails.
- Each package once, however many paths reach it; one name in two providers is refused (one folder).
- Each provider's variant: the recipe's function for it (``Project.provider(..., variant=)``), else the consumer's
  own, else the most compatible one (``platform.most_compatible``); a headers package: the one of the consumer's
  system. Which configuration of a package a build links is the build system's (csCMake: ``MAPPED_TO``, ``BASED_ON``
  of each project): not checked here.
- What was picked is said, with why and the trail that reached it (``Picked.describe``).

Where a release is (``ci.provide_work``): a folder of this machine (the developer's ``[providers.<name>] folder`` in
``cs-workspace.local.toml``: a local release, a warning in every run); none: its GitHub release, the tag
``v<version>`` of the provider's repository beside the recipe's own (``host``, ``release_url``), what is needed of it
downloaded into ``<workspace>/downloads/<project>-<version>`` (``download_folder``).
"""

import re
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import Enum, StrEnum
from pathlib import PurePosixPath
from typing import Any

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Package
from csorchestrator.domain.platform import Difference, most_compatible
from csorchestrator.domain.release import Manifest, PackageBuilt, platform_data, platform_from_data, release_tag
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import Variant
from csorchestrator.domain.system import SystemPackage, each_once, needed_by
from csorchestrator.domain.workspace import Area

THE_RECIPE = "the recipe"


class ProvidingCode(StrEnum):
    VARIANT = "provide.variant"
    DATA = "provide.data"
    VERSION_CLASH = "provide.version-clash"
    PROVIDER_UNKNOWN = "provide.provider-unknown"
    VARIANT_MISSING = "provide.variant-missing"
    PACKAGE_UNKNOWN = "provide.package-unknown"
    PACKAGE_MISSING = "provide.package-missing"
    PACKAGE_TWICE = "provide.package-twice"
    NOT_REACHED = "provide.not-reached"
    PICKED = "provide.picked"
    """A provider's variant that is not the consumer's own (an info: what was taken, why, from where)."""


class Choice(Enum):
    """Why a provider's variant was picked for a consumer's."""

    EXACT = "exact"
    """The consumer's own variant."""
    AUTOMATIC = "automatic"
    """The most compatible one (``platform.most_compatible``): its differences say how it differs."""
    RECIPE = "recipe"
    """The recipe's function for the provider (``Project.provider(..., variant=)``)."""


DIFFERENCE = {
    Difference.GENERIC: "generic code",
    Difference.COMPILER: "another compiler",
    Difference.COMPILER_VERSION: "another compiler version",
    Difference.GENERATOR: "another generator",
}


def libs_folder(variant: Variant) -> PurePosixPath:
    """Where the providers' packages of ``variant`` are: ``libs/<variant>`` (csCMake's ``CMAKE_PREFIX_PATH``)."""
    return Area.LIBS.folder / variant.name


def download_folder(provider: str, version: str) -> PurePosixPath:
    """Where a provider's release is downloaded, its files as in the release."""
    return Area.DOWNLOADS.folder / f"{provider}-{version}"


def release_url(host: str, provider: str, version: str, file: str) -> str:
    """A file of a provider's GitHub release: ``<host>/<provider>/releases/download/v<version>/<file>``."""
    return f"{host}/{provider}/releases/download/{release_tag(version)}/{file}"


@dataclass(frozen=True)
class ProviderRequest:
    """A provider the recipe declares, for one variant: its version, the packages its repositories name (none: one
    declared for the chain, its version and variants there), and the provider's variants for this one, best first,
    from the recipe's function (``None``: picked as usual)."""

    name: str
    version: str
    packages: tuple[str, ...] = ()
    variants: tuple[str, ...] | None = None

    def describe(self) -> str:
        return f"{self.name} {self.version}" + (f" ({', '.join(self.packages)})" if self.packages else "")


@dataclass(frozen=True)
class Wanted:
    """What a variant of a recipe takes of its providers."""

    variant: Variant
    requests: tuple[ProviderRequest, ...]
    system: str
    """The variant's system: the one of the headers packages taken."""
    avoid: tuple[Difference, ...] = tuple(Difference)
    """The differences of a provider's variant from this one, in the order they are avoided (``most_compatible``)."""
    host: str | None = None
    """Where the providers' repositories are (``https://github.com/me``): those of the recipe, unless it says none."""


def shared(wanted: Wanted) -> object:
    """What ``wanted`` says whatever its variant: the variants with the same are in one ``wanted_data``."""
    return wanted.host, wanted.avoid, tuple((r.name, r.version, r.packages) for r in wanted.requests)


def wanted_data(wanted: Sequence[Wanted]) -> dict[str, Any]:
    """The plain JSON data of what variants take, those that share all but what is a variant's own."""
    first = wanted[0]
    assert all(shared(w) == shared(first) for w in wanted)
    return {
        "host": first.host,
        "avoid": [d.value for d in first.avoid],
        "providers": {r.name: {"version": r.version, "packages": list(r.packages)} for r in first.requests},
        "variants": {
            w.variant.name: {
                "system": w.system,
                "platform": platform_data(w.variant.platform) if w.variant.platform is not None else None,
                "chosen": {r.name: list(r.variants) for r in w.requests if r.variants is not None},
            }
            for w in wanted
        },
    }


def wanted_from_data(data: Any, variant: str) -> Result[Wanted]:
    """What ``variant`` takes, from ``wanted_data``."""
    try:
        own = data["variants"].get(variant)
        if own is None:
            message = f"nothing said of the variant {variant}, only of {', '.join(data['variants'])}"
            return Result.failure([Diagnostic.error(ProvidingCode.DATA, message)])
        platform = None
        if own["platform"] is not None:
            read = platform_from_data(own["platform"])
            if read.value is None:
                return Result.failure(read.diagnostics)
            platform = read.value
        chosen = {name: tuple(variants) for name, variants in own["chosen"].items()}
        requests = tuple(
            ProviderRequest(name, r["version"], tuple(r["packages"]), chosen.get(name))
            for name, r in data["providers"].items()
        )
        avoid = tuple(Difference(d) for d in data["avoid"])
        return Result.success(Wanted(Variant(variant, platform), requests, own["system"], avoid, data["host"]))
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        message = f"not what a variant takes of its providers: {type(e).__name__}: {e}"
        return Result.failure([Diagnostic.error(ProvidingCode.DATA, message)])


# --- the chain ---


@dataclass(frozen=True)
class Picked:
    """A provider of the chain: its version, its variant for the consumer's and why, the trail that reached it first
    (the recipe, then a provider and its package at each hop)."""

    provider: str
    version: str
    variant: str
    choice: Choice
    trail: tuple[str, ...]
    differences: tuple[Difference, ...] = ()

    def describe(self) -> str:
        if self.choice is Choice.EXACT:
            why = "this variant"
        elif self.choice is Choice.RECIPE:
            why = "the recipe's choice"
        else:
            why = "the most compatible: " + ", ".join(DIFFERENCE[d] for d in self.differences)
        return f"{self.provider} {self.version}: {self.variant} ({why}), from {_trail(self.trail)}"


_PICKED = re.compile(r"(?P<taken>.+?: \S+) \((?P<why>[^()]*)\), from (?P<trail>.+)")


@dataclass(frozen=True)
class PickedNote:
    """A ``provide.picked`` note read back into its parts (a recorded run keeps its text only): the provider's
    variant taken (``tpbl 1.0.0: <variant>``), why, the trail that reached it."""

    taken: str
    why: str
    trail: str


def read_picked(message: str) -> PickedNote | None:
    """The parts of a ``Picked.describe()`` text; ``None``: not one."""
    found = _PICKED.fullmatch(message)
    return PickedNote(found["taken"], found["why"], found["trail"]) if found else None


@dataclass(frozen=True)
class Unpack:
    """A package to unpack: its provider, its name and what the provider's release holds of it."""

    provider: str
    name: str
    built: PackageBuilt


@dataclass(frozen=True)
class Resolution:
    """The chain of a consumer's variant: its providers in the order reached, the packages to unpack, what they need
    of the system."""

    providers: tuple[Picked, ...]
    packages: tuple[Unpack, ...]
    system: tuple[SystemPackage, ...] = ()


ReadManifest = Callable[[str, str], Result[Manifest]]
"""A provider's release (name, version): its manifest, from wherever it is stored."""
CheckArchive = Callable[[Unpack], Sequence[Diagnostic]]
"""A package's archive where it is stored: its problems (not there, another sha256)."""


def resolve(wanted: Wanted, read: ReadManifest, check: CheckArchive = lambda _: ()) -> Result[Resolution]:
    """The chain of ``wanted``'s variant, breadth first (each provider's trail the shortest), every problem at once:
    a manifest not read, a version clash, no variant fitting, a package unknown or not built, one name in two
    providers, an archive ``check`` refuses. A provider the recipe declares and nothing
    reaches: a warning."""
    return _Chain(wanted, read, check).resolve()


def _trail(trail: tuple[str, ...]) -> str:
    return " -> ".join(trail)


class _Chain:
    """One resolution: the providers reached, their manifests, the packages taken."""

    def __init__(self, wanted: Wanted, read: ReadManifest, check: CheckArchive) -> None:
        self._wanted = wanted
        self._variant = wanted.variant
        self._read = read
        self._check = check
        self._declared = {r.name: r for r in wanted.requests}
        self._problems: list[Diagnostic] = []
        self._picked: dict[str, Picked] = {}
        self._reached: dict[str, tuple[str, tuple[str, ...]]] = {}  # provider: its version, its first trail
        self._manifests: dict[str, Manifest] = {}  # those read with a variant fitting
        self._owner: dict[str, str] = {}  # package: its provider
        self._packages: list[Unpack] = []
        self._system: list[SystemPackage] = []
        self._notes: list[Diagnostic] = []  # the variants not the consumer's own

    def resolve(self) -> Result[Resolution]:
        waiting: deque[tuple[str, str, str, tuple[str, ...]]] = deque(  # provider, version, package, trail
            (r.name, r.version, p, (THE_RECIPE,)) for r in self._wanted.requests for p in r.packages
        )
        while waiting:
            provider, version, package, trail = waiting.popleft()
            manifest = self._reach(provider, version, trail)
            if manifest is not None:
                waiting += self._take(provider, manifest, package, trail)
        warnings = [
            Diagnostic.warning(
                ProvidingCode.NOT_REACHED,
                f"{r.name} {r.version} is declared and nothing uses it here, neither a repository nor a provider",
                hint=f"remove p.provider({r.name!r}, ...) from the recipe",
            )
            for r in self._wanted.requests
            if r.name not in self._reached
        ]
        if self._problems:
            return Result.failure(self._problems)
        resolution = Resolution(tuple(self._picked.values()), tuple(self._packages), each_once(self._system))
        return Result.success(resolution, [*self._notes, *warnings])

    def _error(self, code: ProvidingCode, message: str, hint: str | None = None) -> None:
        self._problems.append(Diagnostic.error(code, message, hint=hint))

    def _reach(self, provider: str, version: str, trail: tuple[str, ...]) -> Manifest | None:
        """The manifest of ``provider`` ``version``, read once; ``None``: not usable (said once)."""
        first = self._reached.get(provider)
        if first is not None:
            if first[0] != version:
                self._error(
                    ProvidingCode.VERSION_CLASH,
                    f"{provider} {first[0]} from {_trail(first[1])}, and {provider} {version} from {_trail(trail)}",
                    hint="one version of a provider in a build: release the providers against the same one",
                )
            return self._manifests.get(provider)
        self._reached[provider] = (version, trail)
        declared = self._declared.get(provider)
        if declared is not None and declared.version != version:
            self._error(
                ProvidingCode.VERSION_CLASH,
                f"{provider} {declared.version} declared by the recipe, and {provider} {version} from {_trail(trail)}",
                hint=f"declare {provider} {version}, the chain's",
            )
            return None
        read = self._read(provider, version)
        if read.value is None:
            self._problems += [replace(d, message=f"{d.message} (from {_trail(trail)})") for d in read.errors]
            return None
        picked = self._pick(provider, version, read.value, trail)
        if picked is None:
            return None
        self._picked[provider] = picked
        self._manifests[provider] = read.value
        if picked.choice is not Choice.EXACT:
            self._notes.append(Diagnostic.info(ProvidingCode.PICKED, picked.describe()))
        return read.value

    def _pick(self, provider: str, version: str, manifest: Manifest, trail: tuple[str, ...]) -> Picked | None:
        """The provider's variant for the consumer's: the recipe's function's first built, else the same, else the
        most compatible."""
        built = list(manifest.variants)
        here = self._variant
        declared = self._declared.get(provider)
        what = f"{provider} {version}"
        if declared is not None and declared.variants is not None:
            chosen = next((v for v in declared.variants if v in manifest.variants), None)
            if chosen is not None:
                return Picked(provider, version, chosen, Choice.RECIPE, trail)
            self._error(
                ProvidingCode.VARIANT_MISSING,
                f"{what} has none of the variants the recipe's function gives for {here.name}: "
                + (", ".join(declared.variants) or "none"),
                hint="its variants: " + (", ".join(built) or "none"),
            )
            return None
        if here.name in manifest.variants:
            return Picked(provider, version, here.name, Choice.EXACT, trail)
        platforms = manifest.expected.platforms
        best = (
            most_compatible([(v, platforms[v]) for v in built if v in platforms], here.platform, self._wanted.avoid)
            if here.platform is not None
            else None
        )
        if best is not None:
            return Picked(provider, version, best[0], Choice.AUTOMATIC, trail, best[1])
        self._error(
            ProvidingCode.VARIANT_MISSING,
            f"{what} (from {_trail(trail)}) has no variant that fits {here.name}",
            hint="its variants: "
            + (", ".join(built) or "none")
            + f"; or choose one in the recipe: p.provider({provider!r}, ..., variant=...)",
        )
        return None

    def _take(
        self, provider: str, manifest: Manifest, package: str, trail: tuple[str, ...]
    ) -> list[tuple[str, str, str, tuple[str, ...]]]:
        """``package`` of ``provider`` taken, once; what it is built against, to be reached."""
        version = manifest.version
        if self._owner.get(package) == provider:
            return []
        if package in self._owner:
            self._error(
                ProvidingCode.PACKAGE_TWICE,
                f"{package} is a package of {self._owner[package]} and of {provider} (from {_trail(trail)}): one"
                f" folder for both",
            )
            return []
        spec = manifest.expected.packages.get(package)
        if spec is None:
            self._error(
                ProvidingCode.PACKAGE_UNKNOWN,
                f"{package}: not a package of {provider} {version} (from {_trail(trail)})",
                hint="its packages: " + ", ".join(manifest.expected.packages),
            )
            return []
        self._owner[package] = provider
        self._system += needed_by(spec.system, self._variant.platform, f"{package} of {provider} {version}")
        built = self._built(provider, manifest, package, spec.kind)
        if built is not None:
            unpack = Unpack(provider, package, built)
            self._packages.append(unpack)
            self._problems += self._check(unpack)
        next_ones = [(provider, version, d, trail) for d in spec.depends]
        hop = (*trail, f"{provider} {version} ({package})")
        for other, needed in spec.uses:
            other_version = manifest.expected.providers.get(other)
            if other_version is None:
                self._error(
                    ProvidingCode.PROVIDER_UNKNOWN,
                    f"{provider} {version}: {package} uses {other}, which its manifest has not as a provider",
                )
            else:
                next_ones.append((other, other_version, needed, hop))
        return next_ones

    def _built(self, provider: str, manifest: Manifest, package: str, kind: Package) -> PackageBuilt | None:
        """What the release holds of ``package`` for this variant: binaries of the variant picked, headers of the
        consumer's system."""
        system = self._wanted.system
        variant = self._picked[provider].variant
        part = variant if kind is Package.BINARIES else manifest.expected.headers_from.get(system)
        record = manifest.variants.get(part) if part is not None else None
        built = record.packages.get(package) if record is not None else None
        what = f"{package} of {provider} {manifest.version}"
        if built is None:
            where = variant if kind is Package.BINARIES else f"the {system} headers"
            self._error(ProvidingCode.PACKAGE_MISSING, f"{what}: not in {where} of the release (a partial release)")
            return None
        return built
