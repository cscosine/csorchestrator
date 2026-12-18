---
name: csorchestrator-usage
description: Using csorchestrator 1.x in a project (a <name>_project.py recipe with create_recipe() on csorchestrator.api, a generated .github/workflows/<name>.yml and <name>-retry.yml, a _csw workspace, a cs-workspace.local.toml). Use when changing what a project builds, downloads or releases (repositories, refs, configurations, providers and their versions, variants, system packages, quality checks, deployments and their smoke tests, samples built as a user of the packages would, triggers), regenerating the workflow, building or working on a library locally, making a release candidate or a final, choosing the csorchestrator version of a project, or reading a failure of a run or of the generated CI. Not for developing csorchestrator itself.
---

# Using csorchestrator

A project has one recipe, `<name>_project.py`: what is checked out and built, for which platforms (**variants**), what is
downloaded from other projects' releases (**providers**) and what is released. The same recipe runs locally and as the
GitHub workflow csorchestrator generates.

The explanation for people, with examples of everything: the
[user guide](https://github.com/cscosine/csorchestrator/blob/main/docs/user-guide.md). The exact names and parameters of
the API: the docstrings of the installed `csorchestrator.api`
(`python -c "import csorchestrator.api as a; help(a.Project)"`); do not invent calls.

## The files

| File | What it is | Edited by |
|---|---|---|
| `<name>_project.py` | the recipe, `create_recipe()` | hand |
| `.github/workflows/<name>.yml`, `<name>-retry.yml` | the CI; runs again the jobs GitHub had no machine for | generated: never by hand |
| `cs-workspace.local.toml` | the developer's own choices on this machine; git-ignored, may be absent | the developer; ask before changing it |
| `_csw/` | the workspace: checkouts, builds, packages; git-ignored | runs. `_csw/src/<library>` may hold the developer's work |

## Commands

In the project's folder, with its `.venv` active (`source .venv/bin/activate`); elsewhere `--recipe <file>` first.

```bash
csorchestrator describe [-p <profile>]     # the steps, the variants here, what would run and why not: builds nothing
csorchestrator status                      # every checkout as it is on disk, offline
csorchestrator run -p <profile> --compiler gcc   # --variant <name>: one variant
csorchestrator runs show --log             # the last run, with its output
csorchestrator generate github [--check]   # the workflows; --check exits 3 when they were out of date
csorchestrator clean build --dry-run       # what a clean would delete: src, build, install, deploy, all
```

Profiles: `all` (default), `checkout`, `checkout-build`, `build` (the sources as they are), `release`, `quality`, `smoke`, and
the developer's. Exit codes: 1 the run failed, 2 nothing ran (wrong command, recipe, profile or plan), 3 `--check`, 70 a bug
of csorchestrator (report in `_csw/.csorchestrator/bug-reports/`).

- After any change of the recipe: `describe` (is it valid), then `generate github`, and both are committed together.
- Do not run the whole of a project to check a change of its recipe (Qt, OpenCV: hours): `describe` and `generate` are
  the checks. One library, one compiler, one configuration is enough locally; CI builds the rest.
- `--yes` and `--mode reset` drop local work without asking: never on your own.

## The recipe

```python
from csorchestrator.api import DEBUG, RELEASE, Check, CsCMake, Project, Recipe, Triggers, Use, cscmake, smoke


def create_recipe() -> Recipe:
    p = Project("myapp", variants=cscmake.default_variants(), git="https://github.com/cscosine", depth=1, version="0.2.0")
    p.repo("csCMake", ref="v2.0.0")
    libs = p.provider("third_party_base_libs", version="0.2.0")
    core = p.repo("myCore", ref="main").build(CsCMake(DEBUG, RELEASE, checks=(Check.TIDY,)))
    core.depends_on(libs["eigen3"]).depends_on(libs["Catch2"], use=Use.TEST).publish()
    app = p.self_repo().build(CsCMake(DEBUG, RELEASE)).depends_on(core)
    app.deployment("app").smoke("bin/myapp", "--smoke", requires=smoke.qt_gui(), assessor=smoke.opengl(4, 1))
    return p.recipe(triggers=Triggers(branches=("main",), schedule="40 4 * * 1"))
```

- Import from `csorchestrator.api` only: stable in 1.x. Any other module may change in any version.
- `version` is the final one (`0.2.0`), also when a candidate is made; often read from `pyproject.toml`.
- `use=`: `BUILD` (default; the consumers of the package need it too), `BUILD_ONLY`, `TEST`, `SOURCE` (reads its sources).
- What a build needs of Ubuntu: `.system(apt=[...], when=On(...), use=...)`. A package's consumers get what its recipe says
  with `Use.BUILD`: never repeat a provider's packages in a consumer.
- Standard profiles are there by default; `checks=` runs in one job on GitHub; `Check.TIDY` needs `clang-tidy==<version>` in
  the development dependencies.
- `smoke(...)` starts the deployment from its archive twice: where it was built, then on a clean machine (Ubuntu, Windows: a
  container; macOS: without Homebrew) with only what its `install-system-packages.sh` installs. Failed on the clean
  one only: the deployment needs something it does not say (the message names the library); add it to the deployment, never
  to the test's `apt`, which is for the test alone. On GitHub the clean Windows is the
  one of the `windows-2022` variants, when there are any. `clean=False`: the first run only. Needs csCMake 2.0 or later.
- A sample of a library (since 1.1) is a `consumer`: `s = p.consumer("csLieSample", folder=lie.folder("sample"),
  checkouts=[cs_cmake])`, then `s.build(CsCMake(RELEASE)).depends_on(lie)` and
  `s.deployment("sample").smoke("bin/csLieSample")`. Built alone on a clean machine with the packages of `depends_on` and
  what they declare, started on another one; never released. `p.folder("samples/fmt")`: sources in the project itself. Its
  `CMakePresets.json` is of the layout `standalone`. It does not find a library of the system: the package that needs it
  does not say so; add it to that repository's `.system(apt=[...])`, not to the consumer's, which is for its own sources.
- Not built with csCMake: `.build(Commands(...))` (csqt6). A variant a provider has not: the most compatible one is taken;
  `provider(variant=...)` or `Project(avoid=...)` change the choice.

Real recipes to copy from: `csfoundation_project.py` (libraries), `csImgTracker_project.py` (an application),
`third_party_base_libs_project.py` (many small ones), `csqt6_project.py` (its own commands), `csopencvcuda_project.py`
(software of the system with scripts).

## Working on one library

Usually in the project that builds it, with a profile in its `cs-workspace.local.toml`, then in `_csw/src/<library>`:

```toml
[repos.csVisOpenGL]
mode = "keep"          # no run touches the checkout

[profiles.vis]
description = "csVisOpenGL and what it needs"
select = [{ tag = "checkout" }, { tag = "provide" }, { step = "build/csCore" }, { step = "build/csVisOpenGL" }]
```

The modes: `update` (default: fetch and fast-forward, stops on local changes), `keep`, `reset` (drops local work). A
branch of a library for everyone (a change across repositories): its `ref=` in the recipe. Only here: `ref` in
`[repos.<name>]`. A provider's release of this machine: `[providers.<name>]`, `folder = ".../_csw/release/<name>-<version>"`.

## Releases

Two tags on one commit, the version of the recipe without and with `-rcN`:

1. `v0.2.0-rc1` builds everything and publishes a pre-release. Consumers can name it: `version="0.2.0-rc1"`.
2. `v0.2.0` builds nothing: it publishes the files of the last candidate of that commit as the final.

- A final therefore always needs a candidate published on its commit, also for a one-line fix.
- Built against a provider's candidate: release the provider first, the recipe stays as it is. Only if the provider's final
  came from another candidate, a new candidate here.
- The workflow's failure says which of these is missing, and what to tag.
- Tags are the user's decision: ask for each one.

## When it fails

- Locally: the end of the run, then `csorchestrator runs show --log`. Missing packages of the system: give the user the
  command it prints; csorchestrator does not install on a developer's machine.
- On GitHub: the failed step has the repository and the phase in its name (`csCore: test debug`). Jobs cancelled with no
  step had no machine: the retry workflow (from the default branch) starts them again when the run has ended; by hand,
  `gh api -X POST repos/<owner>/<repo>/actions/runs/<id>/rerun-failed-jobs`.
- A workflow out of date with the recipe: `generate github`, never a patch of the YAML.

## The version of csorchestrator

The workflow installs the release that generated it. A project moves with
`copier update -d csorchestrator_version=<tag>`, `./setup.sh`, `csorchestrator generate github`, one commit. While
csorchestrator itself is being changed: `./setup.sh --csorchestrator=../csorchestrator`, and
`p.recipe(csorchestrator=FromGit("<branch>"))` for CI; not left in a released project.
