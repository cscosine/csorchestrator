"""csorchestrator: one Python script per project, run locally or as a generated CI, releases as binary packages.

Layers, from top to bottom (each imports only the ones below it; import-linter contracts in pyproject.toml):
application, api, toolbox, engine, backends, stores, domain, foundation.
"""
