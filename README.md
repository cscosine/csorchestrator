<img src="assets/csorchestrator-icon.svg" alt="A conductor with a baton, behind an open score" width="160" align="right">

# csorchestrator

One Python script per project: run locally or as a generated CI, releases as binary packages

**Documentation: [cscosine.github.io/csorchestrator](https://cscosine.github.io/csorchestrator/)**, of the latest release;
the same pages, at this commit, are in [docs/](docs/index.md). New here: the [user guide](docs/user-guide.md), how to build
a project, work on a library, write a recipe and make a release.

<!-- cs-template:begin (this block is owned by cs-project-template: do not edit; the rest of the file is the project's) -->
## Getting started

Requires Python 3.11 or newer and Git.

```bash
./setup.sh                    # Windows: .\setup.ps1
source .venv/bin/activate     # Windows: .\.venv\Scripts\Activate.ps1
```

`setup.sh` creates `.venv`, installs the project with its development tools, and installs the
pre-commit hooks.

Checks and tests:

```bash
pre-commit run --all-files
pytest                        # --run-all: every test, as CI; --run=<marker>: an opt-in group (tests/conftest.py)
```

The shared files (setup, checks, CI, agent rules) come from
[cs-project-template](https://github.com/cscosine/cs-project-template); to bring them to its latest version, on a
branch: `copier update --defaults`.

## Working in VS Code

`./open-code.sh` (Windows: `.\open-code.ps1`) opens VS Code on the repository with the venv active.
<!-- cs-template:end -->

## csorchestrator 1.0 (this branch, `next`)

The new core of csorchestrator, built in slices (plan: `cscosine/.github`,
`plans/PLAN-csorchestrator-architecture.md`, sections 4 and 5). The projects use 0.1.x, released from `main`, until
each moves to 1.0. `migration/reference/` holds the 0.1.x recipes of every project: 1.0 offers every feature they use.

```
src/csorchestrator/
  application   CLI, TUI (Textual), GUI (PySide6), the view-model they share, generators
  api           what a recipe imports: Project, Repo, Provider, the builders; compiled to steps
  toolbox       solved CI and system problems, by name
  engine        profiles, selection, executor (thread-safe, cancellable), events and sinks, guards
  backends      the handlers of each step type: local, GitHub
  stores        releases: GitHub, a local folder
  ci            csorchestrator-ci: a release's work, as a generated workflow runs it (no recipe)
  domain        steps with actions and extras, plans, profiles, events, diagnostics, results (no I/O)
  foundation    file system, git, hashing, processes
tests/          pytest; coverage at least 80%
migration/      the 0.1.x recipes, for reference (removed when every project is on 1.0)
```

A recipe imports from one module, `csorchestrator.api`, and gives what `p.recipe()` returns:

```python
from csorchestrator.api import DEBUG, RELEASE, CsCMake, Project, Recipe, cscmake


def create_recipe() -> Recipe:
    p = Project("libs", variants=cscmake.default_variants(), git="https://github.com/me", version="1.2.0")
    p.repo("csCMake", ref="v1.4.0")
    p.repo("fmt", ref="v12.2.1").build(CsCMake(DEBUG, RELEASE)).publish()
    return p.recipe()
```

In the project's folder, where the script is `<name>_project.py` (another, or from elsewhere: `--recipe <file>`):

```bash
csorchestrator describe                # the steps, the profiles, the variants that run here
csorchestrator run                     # everything, in those variants; --compiler gcc, --variant <name>: fewer
csorchestrator run -p checkout-build   # a profile
csorchestrator gui                     # or tui
csorchestrator generate github         # its workflow
```

For the rest refer to the [user guide](docs/user-guide.md).

What stays as it is in every 1.x, a release only adding to it (`tests/api/snapshots/public_api.txt`): the names of
`csorchestrator.api` and of its helpers `cscmake`, `commands` and `smoke`. What may change in any version:

- every other module, and so what a recipe writes by hand with their types: `p.recipe(steps=, extensions=, rules=,
  profiles=)`;
- `csorchestrator-ci`, the command of the generated workflows: a workflow installs the csorchestrator it was generated
  for; generate it again to move to another.

Each layer imports only the ones below it, and only `application` may import Qt or Textual: import-linter
(`pyproject.toml`) checks both. CI on this branch runs on demand: `gh workflow run ci.yml --ref next`.
