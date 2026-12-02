---
name: csorchestrator-development
description: >-
  Develops csorchestrator itself. On `next`: the new core 1.0 (layers application, api, toolbox, engine, backends,
  stores, domain, foundation), built in the slices of its plan. On `main`: 0.1.x, frozen (fixes only). Use when
  changing csorchestrator's code, its layers or import contracts, its tests, or its CLI / TUI / GUI.
---

# Developing csorchestrator

## Which branch

- **`next`**: csorchestrator 1.0, the new core, in slices S0-S8 of
  `cscosine/.github/plans/PLAN-csorchestrator-architecture.md` (section 4: the layers; section 5: the slices and
  their checks; section 3b: B15-B20). One commit per sub-step, naming it (e.g. `S0b`).
- **`main`**: 0.1.x, used by every project until it moves to 1.0. Frozen: a fix only when it blocks or is clearly
  worth it (as v0.1.4, the smaller archives). Its layout is described by `main`'s own version of this skill.

## The layers (next)

```
application   CLI, TUI (Textual), GUI (PySide6), view-model, generators
api           Project, Repo, Provider, Builder -> steps
toolbox       solved CI / system problems, by name
engine        profiles, selection, executor (thread-safe, cancellable), events, sinks, guards
backends      step handlers per backend: local, GitHub
stores        release stores: GitHub, local folder
domain        the model, no I/O
foundation    file system, git, hashing, processes
```

- Each layer imports only the ones below it; Qt and Textual only in `application` (import-linter contracts in
  `pyproject.toml`; `tests/test_layers.py` keeps the contract's layer list equal to the folders).
- Expected failures are results (`Diagnostic` in a `Result`), never exceptions; every boundary (handler, sink, CLI
  command, UI action) has a guard that turns an unexpected exception into a report (B19), with a test injecting the
  fault.
- No hidden state (B17): what csorchestrator writes is a cache, a log, or the developer's own file.

## Commands

```bash
./setup.sh && source .venv/bin/activate
pytest --cov                   # coverage at least 80% (pyproject.toml)
pre-commit run --all-files     # ruff, mypy strict, import-linter, the launch.json generator
gh workflow run ci.yml --ref next   # CI on this branch: on demand only
```

`.vscode/launch.json` is written by `tools/generate_vscode_launch.py` (a pre-commit hook): never by hand.

## Reference

`migration/reference/<project>/`: each project's 0.1.x recipe, config and generated workflow, verbatim. 1.0 must
offer every feature they use (outputs may differ). Not linted, not run.
