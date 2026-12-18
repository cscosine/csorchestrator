---
name: csorchestrator-development
description: >-
  Develops csorchestrator itself (layers application, api, toolbox, engine, backends, stores, ci, domain, foundation).
  Use when changing csorchestrator's code, its public API, its layers or import contracts, its tests, or its CLI / TUI /
  GUI.
---

# Developing csorchestrator

Work goes on `main`, as everywhere (the org rules). The design and its decisions:
`cscosine/.github/plans/PLAN-csorchestrator-architecture.md` (section 4: the layers; section 3b: B15-B20). A release is a
tag: `vX.Y.Z-rcN` with the version `X.Y.ZrcN` in `pyproject.toml`, the final `vX.Y.Z` with `X.Y.Z`: a generated workflow
installs the tag of the version that wrote it, so the two must agree.

## The layers

```
application   CLI, TUI (Textual), GUI (PySide6), view-model, generators
api           Project, Repo, Provider, Builder -> steps
toolbox       solved CI / system problems, by name
engine        profiles, selection, executor (thread-safe, cancellable), events, sinks, guards
backends      step handlers per backend: local, GitHub
stores        release stores: GitHub, local folder
ci            csorchestrator-ci: a release's work on plain values, the runner's code (no recipe, no plan)
domain        the model, no I/O
foundation    file system, git, hashing, processes
```

- Each layer imports only the ones below it; Textual only in `application.tui`, Qt only in `application.gui`
  (thin shells drawing `application.view_model`; the words and marks they share in `application.presentation`) (import-linter contracts in
  `pyproject.toml`; `tests/test_layers.py` keeps the contract's layer list equal to the folders).
- Expected failures are results (`Diagnostic` in a `Result`), never exceptions; every boundary (handler, sink, CLI
  command, UI action) has a guard that turns an unexpected exception into a report (B19), with a test injecting the
  fault.
- No hidden state (B17): what csorchestrator writes is a cache, a log, or the developer's own file.
- Complete or absent: a handler's output is either whole or not there, so a stop or a crash at any moment leaves
  nothing half-made (download or extract to a temporary path in the same folder, then rename; a clone likewise). A
  command stopped by the user is a not-ok `Result` (`process.interrupted`): the handler must not record the work as
  done; the executor reports the step as interrupted, not failed.
- Types decide, strings do not: a closed set is an `Enum` or a union matched with `match` + `assert_never` (events,
  plan decisions, process outcomes); an open one is an interface with methods (`Target`, `ActionChoice`, `Scope`,
  `Resource`). `None` means "no such data", never a category. Strings are user identifiers (step ids, tags, action
  names) and prose. Each module has a `StrEnum` of its diagnostic codes.
- No mini-languages: a value is never a compound string parsed later (`"id:action+action"`, `"id@variant"`). In code
  the types are built directly (`Selection(target=StepTarget("sleep"), actions=NamedActions(("nap",)))`); in a text
  format the structure is the format's own (TOML tables and lists, CLI options), each value one identifier, an
  unknown key an error. A step's identity is fields too (`StepKey(id, scope)`).
- `make_plan` validates the whole recipe, like a compiler, whatever the profile selects: each step's generic rules
  and its own (`Step.validate()`), the claims of every step against each other (`Step.claims()`: two steps never
  write one place differently; the same work is done once), the plan rules (`rules=`, checks across steps). What
  needs I/O is the backend's `check()`, on the selected steps only, before the first step.
- One plan holds every variant of the matrix (`Step.scope`: `Common` or `PerVariant`; `Variant.platform` its typed
  parts); a step is its `StepKey` (id and scope as fields, never encoded in the id). Build configurations are an
  axis of the actions, not of the scope: `Step.configurations()`, kept per selection (`Selection.configurations`),
  the plan's `ActionRun`s, `context.configurations` in the handler; a backend keeps its state
  across the whole run in its `BackendRun` (`begin` → `context` per action → `finish`). The executor is the same for
  every backend: it runs locally, it will write the GitHub workflow (S7), failing first and loud in both.
- The backends are csorchestrator's (`local`, `github`; built by `api.extension.make_backend`, the command picks
  one). Its own step kinds have their handlers in `backends/builtin.py`, in every backend (a test
  checks each kind of `domain`); a project's own kinds come as `Recipe.extensions` (the smoke project's fake steps:
  local only).
- The developer's choices change steps before the plan, never the recipe: `Session.steps(profile, mode)` applies
  the run-wide mode, then per checkout the profile's mode, then `[repos.<id>]` of `cs-workspace.local.toml`
  (`domain.checkout.choose_checkouts`); validation, claims, `describe` and the destructive confirmation see the
  chosen steps. A kind whose steps do not depend on each other sets `concurrent = True`: the executor groups
  consecutive ones without `needs` between them (`engine.executor.concurrent_groups`).
- `Step.group` is a view and a selection, never an order: the tree puts consecutive steps of one group (more than one)
  under it (`view_model.make_tree`); the order is the graph's: `needs` may name any step, `domain.plan.run_order`
  keeps the recipe's order wherever the needs allow it (a cycle fails `make_plan`); runs, `describe` and the tree
  follow it. The layout in layers is `application.graph.layout` (`ViewState.graph`): `describe --graph` prints it
  (`--graph mermaid`: a Mermaid diagram), the GUI draws it (`gui/graph.py`, the Graph tab), the TUI lists it (`v`).
- The configurations of the step commands: `RunViewModel.configurations_form` / `set_configuration` (the session's
  toggles; retry and the extras run on those on). A row's recipe, disk and last-run parts are `StepRow.fresh()`: a
  new field of that kind goes there, or a plan or a past run drops it.
- Profiles composed in the UIs: the editor's view-model is `application.profile_editor.ProfileEditor`
  (`ProfileEditor.open(vm, new=)` from `RunViewModel.editing`; a save tells `RunViewModel.profile_saved`); its
  shells are `gui/profile_editor.py` (a dialog; `run_editor` is the tests' hook) and `tui/profile_editor.py` (a
  modal screen). Its edits stay in it until Save; the checkout choices stay the main window's. The shells draw its
  lists in place when their rows are the same (the scroll and the picks stay): rebuild only when the rows change.
- What the tree shows: `ViewState.shown(key)` (`only_running`, `set_only_running`); the GUI hides items, the TUI
  builds its tree again (under `prevent(Tree.NodeHighlighted)`: the cursor the new tree moves is not the user's
  choice). The words of a row: `presentation.plan_text`, `row_line`, `group_line`.
- A kind's rules: `validate` (the step), `validate_against` (the recipe), `validate_run` (one action on the
  configurations a profile asks: e.g. a partial `delete-build` of a multi-config build refused).
- `CsCMakeBuild` (`domain.cscmake_build`): a csCMake project in one variant (csCMake's folders, presets and
  layouts; `CMakeBuild` is kept for a plain CMake build, another kind); its source a checkout in
  `<workspace>/src/<name>` (layout `src`) or the project itself (layout `standalone`, workspace
  `<project>/_csw`), their `-short` ones said by the recipe (`folders=BuildFolders.SHORT`: the plan needs the build
  folders before the checkout is there; checked against the source), included from csCMake's `presets/layout/` or defined by the project itself (a fork: its own
  `cscmake-project-setup`, the layout read from its `CSCMAKE_WORKSPACE_ROOT`, `backends.local_cscmake.read_layout`);
  its commands built once, in the build's `BuildOrder`
  (`domain.cscmake_build.commands`), run locally (`backends.local_cscmake`) or written as workflow steps, one per command
  (`backends.github_cscmake`); csCMake's naming and its project-API builder (`CsCMake`) in `toolbox.cscmake`. The sources are named before the plan
  (`name_sources`, in `Session.steps`). What a backend checks before the run is a kind's check
  (`Handlers.checks`, given `Places`).
- A release (`domain.release`): `Expected` from the recipe, a `Record` per variant, `merge` into the `Manifest`.
  A consumer reads a newer csorchestrator's as far as it goes (`Manifest.not_known`): an addition to the format must
  leave the published csorchestrators able to read it, or change its `schema`.
  A variant's part, in `<workspace>/release/<variant>` (`domain.packaging`, made by the project API when something
  is published): `PackageStep` (its build's `Step.installed()` as a deterministic tar.gz, `ci.release_work`;
  group `package`), a `DeploymentStep` per deployment the recipe names (`Repo.deployment`, `deployment/<name>`: csCMake's
  `cs-deployments.json` read, an archive per configuration, `ci.deployment_work`; in the manifest, ignored by the
  consumers), `RecordStep` (`release-manifest`, the variant's record; `in_graph = False`); then `ReleaseStep`
  (`release`, common, needs every variant's part: `plan.resolve_needs`; `release/<project>-<version>`, as a GitHub
  release). Everything a build makes has the recipe's version, the final one. In a generated workflow the first job,
  `tag`, says what the run is for (`RunKind`): the tag `v<version>-rc<n>` builds, then `publish` gives the release the
  candidate's version (`release.stamped`, `ci.promote_work`) and makes the pre-release; `v<version>` runs `promote`
  alone, the last candidate published on that commit as the final (`Manifest.promoted_from`). The
  providers' packages: `domain.provide_step.ProvideStep` (`provide`, one per variant, every
  provider of the recipe as a `ProviderRequest`; `choose_providers` in `Session.steps`). `domain.providing` is the chain
  on plain values (`Wanted`): `resolve` walks it (manifests through a reader), picks each provider's variant
  (`platform.most_compatible`, or the recipe's `variant=` function) and says why with its trail (`Picked.describe`).
  `ci.provide_work.make_provide` is the work, the same locally (`backends.local_provide`) and on a runner
  (`csorchestrator-ci provide`): the manifests from the `[providers.<name>]` folders, else the GitHub release downloaded
  into `downloads/` (`foundation.download`), every archive checked, then unpacked into `libs/<variant>/<package>`. The
  workflow step (`backends.github_release.provide_fragment`) is one for every variant, what each takes in its
  `CSORCHESTRATOR_PROVIDERS`.
- The retry workflow (`backends.github_retry`, `Recipe.retry`): written by `generate github` beside the workflow,
  plain bash and `gh`; its test runs the script against a stand-in of `gh`. This repository's own,
  `smoke-github-retry.yml`, comes from the GitHub smoke's recipe and covers `ci.yml` too (`Retry.also`).
- What a build needs of the system (`domain.system`): `Repo.system(apt=, software=, when=, use=)` as `SystemNeed`; its
  condition `On` is data, matched against the consumer's variant; with `Use.BUILD` in the manifest
  (`PackageSpec.system`). `needed_by` makes it a `Needed` for one platform, `resolve` adds up those of the packages taken
  (`Resolution.system`). The step `system` (`domain.system_step`) is the first of the plan: locally it looks and never
  installs (`backends.local_system`; the providers' manifests only, `provide_work.system_needs`; every variant of the
  run at once). On a runner `csorchestrator-ci provide` writes what the providers need in
  `libs/<variant>/.csOrchestratorSystem` and `csorchestrator-ci system` (`ci.system_work`), right after, installs it.
  `SystemSoftware` is for what apt does not have at the version needed: two scripts of the project per system, a check and
  an install (`ci.software_work`: the check again is what says the install worked; tried again with waits).
  csorchestrator knows no software by name: CUDA's scripts are in the recipe of the project that needs it.
- The quality checks (`domain.quality`: `Check`, csCMake's presets of each, the variants that can): asked of the builder
  (`Builder.checks`), compiled to a `QualityStep` per repository in every variant that can, `in_workflow` in the one a
  generated workflow checks. The kind is `on_request`: `AllSteps` leaves it out, `Profile.for_workflow` puts it back.
  `ci.quality_work.make_quality` is the work, the same locally (`backends.local_quality`, after the check of the pinned
  clang-tidy before the run) and on a runner (`csorchestrator-ci quality`); `backends.github_quality` says which
  workflow steps run after a failure.
- The smoke tests of a deployment (`domain.smoke.SmokeTest`, `DeploymentOf.smoke`): a `SmokeStep` each, in every variant
  whose system has a program to start; `on_request`, as the quality checks. What a run needs is a `Requirement`
  (`Env`, `Files`, `Apt`, `Display`, `SoftwareOpenGL`: data, combined in `domain.smoke.combined`; made by
  `toolbox.smoke`): a framework's is a helper returning a tuple of them, never an option of `smoke()`. `ci.smoke_work.make_smoke` is the work, the same locally and
  on a runner (`backends.smoke`), of the archives the deployment's step made. An assessor is the project's code: loaded
  from its own file, every exception of it a diagnostic. A common one is data too (`OutputHas`, `FileWritten`, `OpenGL`),
  its check a function of `ci.smoke`: a new one is a kind in `domain.smoke.AnyAssessor`, its function, its option of
  `csorchestrator-ci smoke` and its maker in `toolbox.smoke`. Mesa for the Windows runners: `ci.mesa` (a new version with
  its sha256). The second run's machine is `ci.clean_machine`: only the program is in it, never csorchestrator, an assessor
  or the screen's packages, which could hide a need; none available is an error on GitHub and a warning here. Its real
  container: `pytest --run=slow tests/ci/test_clean_machine.py`.
- A consumer (`Project.consumer`, `api.project.Consumer`): a `ConsumerStep` per variant (`domain.consumer_step`,
  `consumer/<name>`, tagged and `on_request` as the smoke tests), csCMake's build of the layout `standalone` in a
  workspace made for it alone: its sources, its `checkouts`, the packages it depends on and nothing more. The packages of
  the project are the archives the release has, unpacked. `ci.consumer_work.make_consumer` is the work, the same locally and
  on a runner (`backends.consumer`, `csorchestrator-ci consumer`). The clean machine is `ci.clean_machine`'s, with the
  tools of `ci.build_tools` (the compiler of the system, CMake and Ninja of `ci.pinned`: a new version with its sha256);
  a Windows runner has instead an environment of the build tools only (`windows_environment`), the project's workspace
  renamed while it builds. Its deployments go in `consumers/<variant>/<name>` and have `SmokeStep`s on the clean
  machine only (`SmokeStep.here` false). Providers only consumers use are downloaded, and left out of the manifest.
- A deployment's name is unique in its repository: elsewhere (step ids, folders, the manifest) it is
  `Deployment.named_in(project)`, the name alone for the project's own repository, else `<repository>-<name>`.
- A build is a `SourcedBuild` (`domain.cscmake_build`): csCMake's (`CsCMakeBuild`) or the recipe's own commands
  (`domain.command_build.CommandBuild`, the builder `toolbox.commands.Commands`, both handlers in
  `backends.command_build`).
- The project API (`api.project`, plan B13): `Project`, `p.repo(name, ref=, folder=)`, `.build(builder)`,
  `.depends_on(*repos)`, `.publish(Package)`, compiled to the domain's steps (`Checkout`, the builder's step) and
  mixable with steps written by hand. It knows no build tool: a `Builder` (protocol; `toolbox.cscmake.CsCMake`) makes
  the build step and names the workspace folders it requires; the repositories in them are needs of each build
  (csCMake is a repository checked out in `src/csCMake`, as any other). Mistakes are `ProjectError`s before the run.
- What a recipe imports is `csorchestrator.api` only (`api/__init__.py`, with the `__all__` of `toolbox.cscmake`,
  `toolbox.commands`, `toolbox.smoke`): stable in 1.x, its names, parameters and defaults in
  `tests/api/snapshots/public_api.txt` (rewritten with `CSORCHESTRATOR_UPDATE_SNAPSHOTS=1 pytest
  tests/api/test_public.py`): a line more is an addition, one changed or gone a major version. A type a recipe needs is
  exported there, never imported from its module. `csorchestrator-ci` and the steps, extensions, rules and profiles
  written by hand are not stable.
- Enums wherever a set is known, no string literal repeated (user rule): a name used twice is a constant or an enum
  member (`domain.workspace` for the workspace's folders, `CheckoutSetting` / `BuildSetting` for a step's settings,
  `RecordKey` for the run record, read back by `engine.history`). `describe` shows a build's state on disk from
  `application.builds`.
- Deleting: a step's own places come from its claims (`Step.deleted_by`: `delete` every claim, a kind's own deletes
  some; done by `LocalBackend.handler_for` for every kind: a kind never writes its own delete); an area of the
  workspace is `engine.clean` (plan, then apply; git checkouts with local work kept). Both move a place aside first
  (`foundation.files.move_aside`), then delete:
  never half deleted. A checkout's `reset` drops local work without downloading again; nothing re-clones but a
  folder that is not the recipe's repository.
- Every option a UI user needs is in the UIs, none only in a file (user): the developer's file is written by
  `engine.save_profile` (appended, read back before writing) and `engine.move_workspace` (the `workspace` key), not
  by hand.
- The workspace: `<project>/_csw`, a link where the developer's file says (`engine.workspace_link`); opened by
  `application.opening` (CLI and start screens alike). Moving it is destructive (user): it starts empty in the new
  place (builds hold absolute paths), the old content cleaned as `clean all --history`, never carried.
- The shells' bar holds only what is the run's (profile, run, stop, the Clean menu); a step kind's options (a checkout's mode) are
  in the details, for the selection (a step, a group). The run-wide `--mode` is the CLI's only.
- A layout change is checked at real sizes, on a large recipe: `pytest --run=usability` (`tests/usability`: the
  UIs driven by mouse and keys, screenshots to `$CSORCHESTRATOR_SHOTS`; manual, not in `--run-all`). Variants are
  drawn by their short names (`application.variant_names`, `StepRow.name`); `StepRow.label` stays the full one (the
  history's key).
- The developer's tools (file manager, terminal, VS Code, the generator's IDE file) are `toolbox.opener`: `launch_for`
  says the command per system, or `None` when the host has none (the UIs offer only what is found). The
  view-model's `places` / `open_place` start them through its `launch` (`foundation.process.start_detached`; a test
  passes a recording one): never part of a run, never waited for. VS Code goes through the repository's
  `open-code.sh` / `.ps1`, not a second mechanism.
- `generate github` (`application.generate`): the plan through the GitHub backend (each handler writes its step's
  workflow steps, `Fragment`s, given back in plan order: concurrent steps finish in any), assembled by
  `backends.github_workflow` (the runner table; one matrix job: the variants' steps merged, those not every variant
  has under an `if`; the common steps in it; `Triggers`) and written by `foundation.yaml_text` (no YAML
  dependency: the core has none). Deterministic: the same recipe, the same file. Its snapshot,
  `tests/application/snapshots/generate_github.yml`: rewritten with `CSORCHESTRATOR_UPDATE_SNAPSHOTS=1 pytest
  tests/application/test_generate.py`, the diff reviewed. `.github/workflows/smoke-github.yml` (from
  `smoke_github.py`) is regenerated by the `smoke-github-workflow` hook: a generator change commits
  its new YAML with it, linted by actionlint, and proves itself on GitHub's runners when pushed.
- csorchestrator's own work in a release is the layer `ci` (user, 2026-12-13: the workflow independent of the recipe,
  the runner's code minimal): `ci.release_work` does it on plain values (`PackageWork`, `RecordWork`, `ReleaseWork`),
  `ci.promote_work` gives a release another version (`StampWork`, `PromoteWork`),
  `ci.summary` is what a job's summary on GitHub says (Markdown, from the manifest: no option of a command),
  `ci.command_line` is `csorchestrator-ci` (`words` writes a command, `work_of` reads it). `backends.release_steps`
  makes the work of a step of a plan: `backends.local_release` does it, `backends.github_release` writes its command.
  Nothing of a recipe, a plan or the engine in `ci`: `tests/ci/test_isolation.py` lists every module it loads, one
  more is a decision. A fragment says what it needs on the runner (`RunnerNeed`), its job (`JobKind`)
  and the matrix fields its steps read (`matrix`, `matrix_field`: the same step with another value per variant is one
  step, run where the field is set).
  `tests/application/test_generated_release.py` runs the generated commands, a folder per job.
- A Textual widget that changes while it is removed breaks: a picker the details need is mounted once and shown or
  hidden (`#step-mode`), not mounted anew at each redraw as the buttons are.
- Commands get no stdin: a command that asks a question fails instead of hanging.

## Commands

```bash
./setup.sh && source .venv/bin/activate
pytest --cov                   # coverage at least 80% (pyproject.toml)
pre-commit run --all-files     # ruff, mypy strict, import-linter (no tests: pytest is its own step)
gh workflow run ci.yml --ref feature/<topic>   # CI of a branch; `main`: at every push

# the smoke project (fake steps, offline); it writes only in tests/smoke/_csw (git-ignored)
csorchestrator --recipe tests/smoke/smoke_recipe.py describe -p happy
csorchestrator --recipe tests/smoke/smoke_recipe.py run -p happy   # or faults
csorchestrator --recipe tests/smoke/smoke_recipe.py runs show --log  # the last run, with each step's output
csorchestrator --recipe tests/smoke/smoke_recipe.py runs show --markdown  # its report (application.report)
csorchestrator --recipe tests/smoke/smoke_recipe.py tui      # or gui: the shells over the view-model

# real builds: csCMake from GitHub, smokeA <- smokeB <- smokeApp (tests/smoke/projects) in this host's variant
csorchestrator --recipe tests/smoke/smoke_recipe.py run -p build-all-debug   # or builds: every configuration
pytest --run=slow,git tests/application/test_smoke_builds.py               # the same, in a test (Linux)
```

## Reference

`migration/reference/<project>/`: each project's 0.1.x recipe, config and generated workflow, verbatim. 1.0 must
offer every feature they use (outputs may differ). Not linted, not run.
