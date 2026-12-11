"""Providers (plan S3d, S3e): the releases of other projects a recipe builds against, and theirs.

``ProvideStep`` (``provide``, one per variant): every provider of the chain (the recipe's, then theirs, recursively)
resolved whole (``resolve``), then the packages the recipe's repositories name, and those they are built against,
unpacked into ``<workspace>/libs/<variant>/<package>``, where csCMake's ``CMAKE_PREFIX_PATH`` finds them.

- One version per provider: the recipe's and every path's to it the same, else an error naming both trails.
- Each package once, however many paths reach it; one name in two providers is refused (one folder).
- Each provider's variant: the recipe's function for it (``Project.provider(..., variant=)``), else the consumer's
  own, else the most compatible one (``platform.most_compatible``); a headers package: the one of the consumer's
  system. Each binaries package holds the configurations a multi-config consumer builds (its configure needs every
  one).
- What was picked is said, with why and the trail that reached it (``Picked.describe``).

Where a release is: a folder of this machine (``folders``, the developer's ``[providers.<name>] folder`` in
``cs-workspace.local.toml``: a local release, a warning in every run); none: its GitHub release (S3g).
"""

import re
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum, StrEnum
from pathlib import Path, PurePosixPath

from csorchestrator.domain.claims import Claim, Folder
from csorchestrator.domain.configuration import Configuration, describe_configurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Package
from csorchestrator.domain.platform import Difference, avoid_order, most_compatible
from csorchestrator.domain.release import Manifest, PackageBuilt
from csorchestrator.domain.result import Result
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.domain.step import Step
from csorchestrator.domain.workspace import Area

PROVIDE_ID = "provide"
THE_RECIPE = "the recipe"


class ProvidingCode(StrEnum):
    VARIANT = "provide.variant"
    VERSION_CLASH = "provide.version-clash"
    PROVIDER_UNKNOWN = "provide.provider-unknown"
    VARIANT_MISSING = "provide.variant-missing"
    PACKAGE_UNKNOWN = "provide.package-unknown"
    PACKAGE_MISSING = "provide.package-missing"
    PACKAGE_TWICE = "provide.package-twice"
    CONFIGURATION = "provide.configuration"
    NOT_REACHED = "provide.not-reached"
    PICKED = "provide.picked"
    """A provider's variant that is not the consumer's own (an info: what was taken, why, from where)."""


class ProvideSetting(StrEnum):
    """The values of a provide step, by name (its run record)."""

    PROVIDERS = "providers"
    AVOID = "avoid"
    FROM = "from"
    CONFIGURATIONS = "configurations"


class Choice(Enum):
    """Why a provider's variant was picked for a consumer's."""

    EXACT = "exact"
    """The consumer's own variant."""
    AUTOMATIC = "automatic"
    """The most compatible one (``platform.most_compatible``): its differences say how it differs."""
    RECIPE = "recipe"
    """The recipe's function for the provider (``Project.provider(..., variant=)``)."""


_DIFFERENCE = {
    Difference.GENERIC: "generic code",
    Difference.COMPILER: "another compiler",
    Difference.COMPILER_VERSION: "another compiler version",
    Difference.GENERATOR: "another generator",
}


def libs_folder(variant: Variant) -> PurePosixPath:
    """Where the providers' packages of ``variant`` are: ``libs/<variant>`` (csCMake's ``CMAKE_PREFIX_PATH``)."""
    return Area.LIBS.folder / variant.name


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


@dataclass(frozen=True, kw_only=True)
class ProvideStep(Step):
    """The providers' packages of this variant: the recipe's ``requests``, and through them the chain."""

    requests: tuple[ProviderRequest, ...]
    system: str
    """This variant's system: the one of the headers packages taken."""
    configurations_needed: tuple[Configuration, ...] = ()
    """What each binaries package must hold (a multi-config consumer: every configuration it builds); none: no check."""
    avoid: tuple[Difference, ...] = tuple(Difference)
    """The differences of a provider's variant from this one, in the order they are avoided (``most_compatible``)."""
    folders: tuple[tuple[str, Path], ...] = ()
    """The release folders of this machine, by provider (``[providers.<name>] folder``); a provider without one: its
    GitHub release."""

    @property
    def variant(self) -> Variant | None:
        return self.scope.variant if isinstance(self.scope, PerVariant) else None

    def folder(self, provider: str) -> Path | None:
        return dict(self.folders).get(provider)

    def validate(self) -> tuple[Diagnostic, ...]:
        if self.variant is not None:
            return ()
        return (Diagnostic.error(ProvidingCode.VARIANT, f"{self.key.describe()!r} is not in a variant", step=self.key),)

    def claims(self) -> tuple[Claim, ...]:
        variant = self.variant
        if variant is None:
            return ()
        return (Claim(Folder(libs_folder(variant)), "the providers' packages"),)

    def settings(self) -> tuple[tuple[str, str], ...]:
        folders = "; ".join(f"{name}: {folder}" for name, folder in self.folders)
        return (
            (ProvideSetting.PROVIDERS, ", ".join(r.describe() for r in self.requests)),
            (ProvideSetting.AVOID, ", ".join(_DIFFERENCE[d] for d in avoid_order(self.avoid))),
            (ProvideSetting.FROM, folders or "their GitHub releases"),
            (ProvideSetting.CONFIGURATIONS, describe_configurations(self.configurations_needed)),
        )


def choose_providers(steps: Sequence[Step], folders: Mapping[str, Path]) -> tuple[Step, ...]:
    """The steps with the developer's release folders (by provider) applied: every one, a provider of the chain's
    too."""
    chosen = tuple(sorted(folders.items()))
    return tuple(replace(s, folders=chosen) if isinstance(s, ProvideStep) else s for s in steps)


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
            why = "the most compatible: " + ", ".join(_DIFFERENCE[d] for d in self.differences)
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
    """The chain of a consumer's variant: its providers in the order reached, the packages to unpack."""

    providers: tuple[Picked, ...]
    packages: tuple[Unpack, ...]


ReadManifest = Callable[[str, str], Result[Manifest]]
"""A provider's release (name, version): its manifest, from wherever it is stored."""
CheckArchive = Callable[[Unpack], Sequence[Diagnostic]]
"""A package's archive where it is stored: its problems (not there, another sha256)."""


def resolve(step: ProvideStep, read: ReadManifest, check: CheckArchive = lambda _: ()) -> Result[Resolution]:
    """The chain of ``step``'s variant, breadth first (each provider's trail the shortest), every problem at once:
    a manifest not read, a version clash, no variant fitting, a package unknown or not built, one name in two
    providers, a configuration missing, an archive ``check`` refuses. A provider the recipe declares and nothing
    reaches: a warning."""
    return _Chain(step, read, check).resolve()


def _trail(trail: tuple[str, ...]) -> str:
    return " -> ".join(trail)


class _Chain:
    """One resolution: the providers reached, their manifests, the packages taken."""

    def __init__(self, step: ProvideStep, read: ReadManifest, check: CheckArchive) -> None:
        variant = step.variant
        assert variant is not None  # validate says so before any run
        self._step = step
        self._variant = variant
        self._read = read
        self._check = check
        self._declared = {r.name: r for r in step.requests}
        self._problems: list[Diagnostic] = []
        self._picked: dict[str, Picked] = {}
        self._reached: dict[str, tuple[str, tuple[str, ...]]] = {}  # provider: its version, its first trail
        self._manifests: dict[str, Manifest] = {}  # those read with a variant fitting
        self._owner: dict[str, str] = {}  # package: its provider
        self._packages: list[Unpack] = []
        self._notes: list[Diagnostic] = []  # the variants not the consumer's own

    def resolve(self) -> Result[Resolution]:
        waiting: deque[tuple[str, str, str, tuple[str, ...]]] = deque(  # provider, version, package, trail
            (r.name, r.version, p, (THE_RECIPE,)) for r in self._step.requests for p in r.packages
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
                step=self._step.key,
                hint=f"remove p.provider({r.name!r}, ...) from the recipe",
            )
            for r in self._step.requests
            if r.name not in self._reached
        ]
        if self._problems:
            return Result.failure(self._problems)
        resolution = Resolution(tuple(self._picked.values()), tuple(self._packages))
        return Result.success(resolution, [*self._notes, *warnings])

    def _error(self, code: ProvidingCode, message: str, hint: str | None = None) -> None:
        self._problems.append(Diagnostic.error(code, message, step=self._step.key, hint=hint))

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
            self._problems += [
                replace(d, step=self._step.key, message=f"{d.message} (from {_trail(trail)})") for d in read.errors
            ]
            return None
        picked = self._pick(provider, version, read.value, trail)
        if picked is None:
            return None
        self._picked[provider] = picked
        self._manifests[provider] = read.value
        if picked.choice is not Choice.EXACT:
            self._notes.append(Diagnostic.info(ProvidingCode.PICKED, picked.describe(), step=self._step.key))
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
            most_compatible([(v, platforms[v]) for v in built if v in platforms], here.platform, self._step.avoid)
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
        built = self._built(provider, manifest, package, spec.kind)
        if built is not None:
            unpack = Unpack(provider, package, built)
            self._packages.append(unpack)
            self._problems += [replace(d, step=self._step.key) for d in self._check(unpack)]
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
        consumer's system; its configurations checked (still returned: its archive is checked too)."""
        system = self._step.system
        variant = self._picked[provider].variant
        part = variant if kind is Package.BINARIES else manifest.expected.headers_from.get(system)
        record = manifest.variants.get(part) if part is not None else None
        built = record.packages.get(package) if record is not None else None
        what = f"{package} of {provider} {manifest.version}"
        if built is None:
            where = variant if kind is Package.BINARIES else f"the {system} headers"
            self._error(ProvidingCode.PACKAGE_MISSING, f"{what}: not in {where} of the release (a partial release)")
            return None
        missing = [c for c in self._step.configurations_needed if c not in built.configurations]
        if kind is Package.BINARIES and missing:
            self._error(
                ProvidingCode.CONFIGURATION,
                f"{what} {built.version} has no {describe_configurations(missing)} (it has"
                f" {describe_configurations(built.configurations)}): a multi-config build configures every"
                f" configuration it builds",
                hint="build fewer configurations here, or release them in the provider",
            )
        return built
