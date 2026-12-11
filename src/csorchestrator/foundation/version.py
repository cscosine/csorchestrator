"""csorchestrator's own version, as installed."""

from importlib.metadata import PackageNotFoundError, version


def csorchestrator_version() -> str:
    try:
        return version("csorchestrator")
    except PackageNotFoundError:  # pragma: no cover - running from a source tree without installing
        return "unknown"
