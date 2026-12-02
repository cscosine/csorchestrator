"""The layers of the package: the folders and the import-linter contract name the same ones, each importable."""

import importlib
import tomllib
from pathlib import Path

import csorchestrator

ROOT = Path(__file__).resolve().parents[1]


def _contract_layers() -> list[str]:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = config["tool"]["importlinter"]["contracts"]
    layers = next(c for c in contracts if c["name"] == "layers")
    return list(layers["layers"])


def test_every_layer_folder_is_in_the_contract() -> None:
    package = Path(csorchestrator.__file__).parent
    folders = {p.name for p in package.iterdir() if (p / "__init__.py").is_file()}
    assert folders == set(_contract_layers())


def test_every_layer_is_importable_and_documented() -> None:
    for layer in _contract_layers():
        module = importlib.import_module(f"csorchestrator.{layer}")
        assert module.__doc__, f"csorchestrator.{layer} has no docstring"
