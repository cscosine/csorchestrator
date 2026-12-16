"""What a piece of work adds to the summary of its job, on the page of the run on GitHub (Markdown): a release, what it
holds (its manifest, merged: one version and one commit of a package, a binaries package and a deployment in every
variant); a smoke test that failed, why. One that passed says nothing: a release is made once every variant's job
passed, its smoke tests too. What a release holds is in the notes of the GitHub release too (``release_notes``)."""

from collections.abc import Iterable, Sequence
from pathlib import Path

from csorchestrator.domain.configuration import Configuration, describe_configurations
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.package import Package
from csorchestrator.domain.release import Manifest

COMMIT_SHOWN = 12
"""How much of a commit is shown."""


def add(summary: Path, text: str) -> None:
    """``text``, after what the job's other steps wrote."""
    with summary.open("a", encoding="utf-8") as file:
        file.write(text + "\n")


def release_text(manifest: Manifest) -> str:
    """What a release holds, under its name (``release_notes``)."""
    return f"## {manifest.project} {manifest.version}\n\n{release_notes(manifest)}"


def release_notes(manifest: Manifest) -> str:
    """The packages, the deployments, the providers and the variants of a release, for its page on GitHub (its name is
    the page's title); it ends with a newline."""
    expected, records = manifest.expected, manifest.variants
    blocks = []
    if manifest.promoted_from is not None:
        blocks.append(f"Promoted from {manifest.promoted_from}.")
    every = f"every variant ({len(records)})"
    if expected.packages:
        rows = [_package(name, manifest, every) for name in expected.packages]
        blocks.append(_table(("Package", "Version", "Source", "Contents", "Built in"), rows))
    if expected.deployments:
        rows = [
            (name, repo, _configurations(d.configuration for r in records.values() for d in r.deployments[name]), every)
            for name, repo in expected.deployments.items()
        ]
        blocks.append(_table(("Deployment", "Of", "Contents", "Built in"), rows))
    if expected.providers:
        blocks.append(_table(("Built against", "Version"), list(expected.providers.items())))
    built = [(v, r.built.csorchestrator, r.built.cscmake or "") for v, r in records.items()]
    variants = _table(("Variant", "csorchestrator", "csCMake"), built)
    blocks.append(f"<details><summary>Variants: {len(records)}</summary>\n\n{variants}\n\n</details>")
    return "\n\n".join(blocks) + "\n"


def smoke_failed_text(deployment: str, errors: Iterable[Diagnostic]) -> str:
    """Why a smoke test failed; it ends with a newline."""
    return "\n".join((f"### ❌ Smoke test of {deployment}", "", "```text", *(d.message for d in errors), "```", ""))


def _package(name: str, manifest: Manifest, every: str) -> tuple[str, ...]:
    expected, records = manifest.expected, manifest.variants
    built = [r.packages[name] for r in records.values() if name in r.packages]
    version = built[0].version if built else ""
    source = next((r.sources[name] for r in records.values() if name in r.sources), None)
    origin = f"{source.ref} ({source.commit[:COMMIT_SHOWN]})" if source is not None else ""
    if expected.packages[name].kind is Package.HEADERS:
        systems = [system for system, variant in expected.headers_from.items() if variant in records]
        return name, version, origin, "headers", ", ".join(systems)
    return name, version, origin, _configurations(c for b in built for c in b.configurations), every


def _configurations(configurations: Iterable[Configuration]) -> str:
    """Each once: a single-config variant and a multi-config one may have others."""
    return describe_configurations(tuple(dict.fromkeys(configurations)))


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = [header, ["---"] * len(header), *([cell.replace("|", "\\|") for cell in row] for row in rows)]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)
