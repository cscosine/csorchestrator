# Changelog

The changes of each csorchestrator release that matter to the projects using it. Releases: the tags of this
repository (`vX.Y.Z`, release candidates `vX.Y.Z-rcN`); `stable` is the last final. A project chooses its version
with the `csorchestrator_version` answer of its template.

## v1.0.0 (unreleased)

The new core (plan `PLAN-csorchestrator-architecture.md`, slices S0-S8); the projects stay on 0.1.x until each moves.

- S0a: the 0.1.x package removed on this branch (it stays on `main`); the empty layers of the new core and their
  import-linter contracts (each layer imports only the ones below it; Qt and Textual only in `application`).
- S0b: the domain, data only: `Step` with its default action and extras (`Action`, `Effect`), `Profile` and
  `Selection` (`"build/csCore:build+install"`, `"tag:libs"`), `make_plan` (the steps validated, the profile applied,
  every problem a `Diagnostic` in a `Result`), the events of a run.
- S0c: the engine and the backends.
  - `Executor`, the same for every backend, runs a plan on the caller's thread or a worker (`start()`, `stop()`,
    `wait()`, `join()`): the backend's preflight first (a handler for every selected step, then its own `check()`),
    every call into the backend guarded (an exception becomes a diagnostic and a bug report in
    `.csorchestrator/bug-reports/`), the rest skipped with the reason after a failure or a stop.
  - `Backend[C]`: handlers per step type, its context type, its state across the run (`begin` / `finish`).
    `LocalBackend` and `LocalContext.run()`: commands in their own process group, no stdin, output line by line,
    killed with their whole tree on a stop (the step `interrupted`; the command's result `process.interrupted`).
  - `EventBus` (ordered, thread-safe), the console sink, the run record. An output that fails is dropped without
    stopping the run, and told at once (`RunNotice`) and at the end.
  - The plan validates the whole recipe whatever the profile selects: a step's own rules (`Step.validate()`), claims
    (`Step.claims()`: two steps writing one place differently is an error; the same work is done once, `Reused`;
    `StepContext.claim()` at run time, checked at once), plan rules across steps (`make_plan(rules=)`).
  - Every step has a scope, `Common` or `PerVariant`: one plan holds the whole matrix. A step is identified by its
    `StepKey` (id and scope, as fields; the same id in two variants is two steps); `needs` names an id, the step of
    the same scope or else the common one. Events and diagnostics name the `StepKey`.
  - Decisions are typed: targets and action choices of a profile, plan decisions, skip reasons, process outcomes,
    diagnostic codes (a `StrEnum` per module); `all` selects every step explicitly, an empty profile is an error.

- S0d: profiles and the command line.
  - `csorchestrator --recipe <script> run -p <profile>` and `describe [-p <profile>]`; a project script with
    `create_recipe() -> Recipe` (its steps, backend, own profiles and plan rules) can also call `main()` itself.
    Two folders, as CMake's source and build folders: the project folder (the script, the developer's
    `cs-workspace.local.toml`) and the workspace (everything written, `.csorchestrator/` included), by default
    `<project>/_csw`, made absolute, created when missing and said so; a workspace that is or contains the project
    folder is refused. Ctrl-C stops the run (its commands killed, the rest skipped); destructive actions are confirmed (`--yes`); exit
    codes: 0 success, 1 failed, 2 nothing ran (wrong recipe, profile or plan), 70 a csorchestrator bug (with its bug
    report), 130 stopped.
  - Profiles: `all`, the recipe's own, the developer's `[profiles.<name>]` in `cs-workspace.local.toml` next to the
    project script: `description` and `select = [{ step = "build/csCore", actions = ["build"], variants =
    ["debug"] }, { tag = "tests" }, { all = true }]` (actions: else the default one; variants: else every one, and a
    common step is in every variant). A name defined twice or an unknown key is an error. No string is parsed: in
    code a profile is built from types (`Selection`, `StepTarget`, `NamedActions`, `OnlyVariants`). Tags are
    validated like step ids.
  - The history of the runs: a folder per run in `<workspace>/.csorchestrator/runs/<run id>/` (the id starts with
    the UTC start time), with `record.json` (each step and action: status, duration, diagnostics; written whole, at
    the start with the state `running` and at the end) and `logs/<n>.<m>-<step>.<action>.log` (the whole output of
    each action, numbered by the step's and the action's position, in the order they ran). The last 50 runs are
    kept. `runs` lists them, `runs show [ID] [--log]` shows one (the last by default, or a unique start of its id;
    `--log` with the output), `runs clean [--yes]` deletes them; none of them loads the recipe.
  - The smoke project, `tests/smoke/smoke_recipe.py`: `Sleep` (extra `nap`), `Shell` (extra `clean`, destructive),
    `LongOutput`, two variants of one step, `Fail`, `Raise`; profiles `happy` and `faults`.

- S0e: the view-model (`application/view_model.py`), plain Python, tested without a display: what the TUI and the
  GUI (S0f) draw and call.
  - `RunViewModel` folds the events of a run into a `ViewState` snapshot: the step tree (a node per step id, its
    variants under it), per step its plan decision, status, action, duration, diagnostics, a log of its last 10000
    lines (the whole one is in the run folder) and its last outcome from the history of the runs (display only); the
    run's phase, notices and diagnostics.
  - Commands: `preview(profile)` (the decisions, nothing runs), `run(profile)`, `stop()`, `retry(step)` (its default
    action alone), `extra(step, action)`, `clean_history()`; each returns `Started`, `Done`, `Refused` (with the
    diagnostics; one run at a time) or `Confirm` (a destructive action or the clean: the UI asks the question, `go()`
    on a yes).
  - Threads: the events come from the worker; the view-model wakes its UI once until the UI takes the changes
    (`take_changes()`: the run, the steps changed, their new log lines), so a long output costs a few wake-ups. A bug
    in the view-model or a failing wake-up is a notice with a bug report, never a stuck UI.
  - `Session` (`application/session.py`): plans a profile and starts a run, the same for the command line and the
    view-model; the run record is the first output of a run, so the others can read it at its end. `KeyTarget`: a
    selection of one step in one scope.

- S0f: the shells over the view-model, `csorchestrator --recipe <script> tui` (Textual, the `[tui]` extra) and
  `gui` (PySide6, the `[gui]` extra; both in `[dev]`): the step tree (decision, status, time; the variants under
  their step id), the selected step's details, its retry and extras (a destructive one asked first), its live log
  (stderr in red); the profile (choosing one previews it), run, stop, history clean; closing stops a run first. The
  words and marks are shared (`application/presentation.py`). A shell whose extra is missing says how to install
  it. Import contracts: Textual only in `application.tui`, Qt only in `application.gui`, the two independent.
  - A step id with variants is selectable as a whole: the details of every variant, their logs (each line marked
    with its variant), Retry and the common extras run on all of them (`retry(*keys)`, `extra(action, *keys)`).
  - The selection starts on the first step and follows the run (the last step that started, fast ones included),
    until the user selects a step; Run (or `f` / Follow) follows again.
  - A past run can be shown, read only: its steps, diagnostics and logs from its run folder (`view(run_id)`, a run
    picker in both shells); every command is refused and greyed meanwhile, the live run goes on behind it.
- S1b: the backends are csorchestrator's, `local` and `github`; the command picks one (`run`, the TUI and the GUI:
  local). A project's own step kinds come with their handlers per backend as extensions: `Recipe(extensions=...)`
  replaces `Recipe(backend=...)`, an `Extension(name)` registers with `@ext.local.handles(MyStep)` /
  `@ext.github.handles(MyStep)`. A step kind with two handlers in one backend fails when the recipe opens
  (`backend.handler.duplicate`); a selected step without a handler in the chosen backend fails its preflight. The
  GitHub backend's handlers add workflow steps (`GitHubContext.add`) to the run's fragments, assembled in S7.
- S1c: the checkout step, `Checkout(id, url, ref, folder, mode, depth, secret)`, csorchestrator's first step kind.
  - Modes: `update` (the default: fetch and fast-forward; fails when the checkout is dirty, on another branch, has
    local commits or cannot fast-forward), `keep` (as it is, no network; a warning when it is not what the recipe
    asks), `clean` (wipe and clone fresh; destructive, confirmed). A missing checkout is cloned in every mode, into a
    temporary folder renamed into place: a stopped or failed clone leaves nothing, a failed `clean` the old one.
  - The ref: a branch (checked out on it, tracking the remote), a tag or a full commit id (detached); resolved with
    `git ls-remote`, a name both branch and tag is an error. `depth`: a shallow clone. `secret`: for an HTTPS URL,
    the token from the environment variable of that name, given to git as a header (never in the URL or on disk),
    in place of one git has already for the host.
  - Extras: `status` and `diff` (read only), `clean`. Its log ends with what it checked out: the requested ref, the
    commit, branch or detached, the modified files.
  - The same repository (SSH or HTTPS), ref, mode and depth in one folder is done once; anything else there is a
    conflict found before the run.
  - GitHub: an `actions/checkout@v6` step (`repository`, `ref`, `path`, `fetch-depth`, `token` from the secret).
  - The smoke project: profiles `checkout` and `checkout-faults`, over bare repositories made in `_csw/remotes`.
- S1d: the developer's choices, and checkouts at the same time.
  - `run --mode update|keep|clean` (also `describe`): the mode of every checkout in the run. Per checkout, by step
    id, over it: `[profiles.<name>.repos.<id>] mode` in a profile, then `[repos.<id>]` in `cs-workspace.local.toml`
    (`mode`; `ref`, another branch, tag or commit; `path`, a checkout of your own, relative to the file, used as it
    is: mode `keep`, never cloned or cleaned, refused in a workflow). A choice for a step that is not a checkout is
    an error; `describe` shows the checkouts as the run does them (`run (default, destructive)` under `clean`).
  - `csorchestrator status`: every checkout as it is on disk (branch or detached, commit, ahead / behind, modified
    files), no network.
  - Consecutive steps of a concurrent kind (`Step.concurrent`: checkouts), with no `needs` between them, run at the
    same time, at most 6; after a failure the ones not started are skipped. The console names the step of each
    output line while several run.
- S1e: groups of steps, and the checkouts in the TUI and the GUI.
  - `Step.group` (a checkout's: `checkout`): consecutive steps of one group, more than one, are shown under the group
    in the tree, in the recipe's order (a group later again is a group of its own); selecting it selects its steps:
    Retry, and the extras they share (a destructive one confirmed once for all). A profile selects a group as a tag
    (`{ group = "checkout" }`). A group is a view and a selection, not an order: the order is the recipe's.
  - The mode of the checkouts, for the session: in the details of the selected checkouts (a group: all of them), over
    the profile's mode and `cs-workspace.local.toml`; retries and extras use it too. A step's options are in its
    details, for what is selected; the bar holds only what is the run's (profile, run, stop).
  - A checkout's details: its ref and mode as the next run does them, your own folder if any, and how it is on disk
    (read again after each run). The log of several steps shown together names the step of each line.
- S1f: reset instead of a new clone, delete, clean by area, depth as a choice.
  - The checkout mode and extra `reset` replace `clean`: the files of a fresh clone at the ref (`checkout --force`,
    `reset --hard`, `clean -xdff`: local changes, untracked and ignored files, local commits dropped), fetching only
    what is not there: seconds instead of a new download. A folder that is not a checkout of the recipe's repository
    is cloned anew. Destructive, confirmed. `--mode clean` and `mode = "clean"` are gone: `reset`.
  - The extra `delete`, for every kind of step, done by the local backend from the step's claims: what the step wrote
    in the workspace, moved aside then deleted (a file in use leaves it whole, reported); the next run makes it again.
    A checkout of one's own (`path`) owns nothing in the workspace: never deleted.
  - `csorchestrator clean src|all [--dry-run] [--yes] [--history] [--discard PATH]`, and the shells' Clean menu (the
    run history, the checkouts, the workspace): the plan first (each place and its size), then asked. The git
    checkouts with work found nowhere else (modified or untracked files, commits on no remote branch or tag) are kept
    unless named with `--discard`; `all` keeps the run history unless `--history`; a link is deleted, not what it
    points to. Does not load the recipe. The areas of csCMake's layout (`build`, `install`, `libs`) come with S2 / S3.
  - `[repos.<id>] depth` in `cs-workspace.local.toml`: the commits fetched (`0`: the full history), over the
    recipe's; a shallow checkout asked for its full history fetches it (`--unshallow`).
  - The shells' "Clean history" button is the Clean menu.
  - A checkout's preview, the same in the step details and in `describe`: repository, ref, depth, mode (with the
    recipe's value when a choice changed it), folder or one's own checkout, the state on disk (branch or detached,
    commit, its tags, shallow, ahead / behind, modified files) and what the next run does by its mode, with the
    failures certain from the local state (`update` on a modified checkout, on another branch, with local commits).
    No network: what the remote has now is the run's to find.
- S1g: every checkout choice in the UIs, and saved as a profile.
  - In the details of the selected checkouts (a group: all of them), beside the mode: the depth (the full history,
    the last commit), the ref (the branches and tags the clone knows suggested; Enter), and for one checkout its
    folder of one's own (a folder picker in the GUI). Each shown in the preview as chosen here.
  - A profile holds every choice of `[repos.<id>]`: `[profiles.<name>.repos.<id>]` takes `path`, `ref`, `mode`,
    `depth`.
  - Save… beside the profile picker, and a question when closing with choices in no profile: the profile previewed
    or run (`all` before any) with the choices made here, saved as a new profile at the end of
    `cs-workspace.local.toml` (the text there kept as it is; a name in use refused; the new text read back before it
    is written), and it is the current profile then. Any profile can be written (steps, a step in one variant, tags,
    groups, all; actions, variants): saving a selection of steps comes with it when the UIs can make one.
- S1h: the UIs say what they do.
  - Each value of a checkout says where it comes from (the recipe, `--mode`, a profile, `cs-workspace.local.toml`,
    chosen here) and the recipe's value when it differs (`describe` too); a step with values that are not the
    recipe's is marked `◆` in the tree, a group counts them. What the next run does is ok, a warning or a failure,
    in its colour.
  - The details are a table by section (step, checkout, log, problems): field, value, where it comes from (the GUI a
    tree, the TUI Rich tables).
  - The mode and depth boxes say what their default gives and from where (`mode: default (keep, profile mine)`), and
    offer the recipe's value (`mode: update [recipe]`). Undo here (the choices made here taken back) and Recipe
    values (the recipe's ref, depth, mode and folder, over a profile and the developer's file) for the selection, and
    for every checkout in the Choices menu.
  - A problems panel under the steps: every error, warning and notice in view (the plan's, the run's, each step's,
    what the next run of a checkout will do by the state on disk, a checkout changed on disk since the last run),
    by group and step, a level filter, the counts in the status bar; selecting one selects its step. The TUI shows
    or hides it with `p`.
  - The checkouts are read again when the window gets the focus (in the background; the TUI where the terminal says
    so, and with `g`); a checkout changed since the last run says how it was then.
  - Clean with checkouts holding work found nowhere else: after the usual question, a second and louder one, a
    checkbox each (unticked: keeping them is the default), their counts (modified, untracked, commits only here),
    the lists in a window of their own (capped), the folder opened in the file manager (GUI); ticked ones are
    deleted too. When only such checkouts are left, Clean asks that question alone.
  - Fixed: a checkout's state on disk is read again when its ref or folder is changed (whether it is at its ref
    depends on the ref).
  - Fixed (TUI): a choice in the Clean menu no longer asks to delete the run history too (the menu's return to its
    prompt was taken for a choice).
- S1i: choices belong to a profile.
  - Leaving a profile with choices not saved (another one picked, the window closed, the TUI quit) asks: Save (one's
    own profiles only), Save as…, Discard (back to the profile as saved), Cancel.
  - A Profile menu beside the picker: Save, Save as…, Duplicate…, Rename…, Delete (confirmed), Discard choices. Save,
    Rename and Delete only for a profile of `cs-workspace.local.toml`; a recipe's profile can be duplicated.
  - Overwrite, rename and delete edit `cs-workspace.local.toml` by its tables (`[profiles.<name>]`,
    `[profiles.<name>.…]`, the comment lines above), the rest kept as it is, the new text read back before it is
    written; a profile written another way (`[profiles]` with inline tables) is refused. A saved profile stands
    alone: nothing names the profile it came from.
  - The ref and path fields apply when left, not only on Enter; a value typed and not applied yet is marked.
  - Each run records the checkout values it used and where each comes from (`settings` in `record.json`); a past
    run shows them ("the run used", a value not the recipe's marked).
- GUI: the checkout choices (ref, depth, mode, one's own checkout) are on the rows of the values they change, in the
  details; for several checkouts, in a row group of their own above them. The details are drawn again in place when
  only their values change: a field being typed in keeps its text and its focus.
- F1a: the choices of the selected checkouts are the view-model's (`choices_form`: which editors, where, their
  values, whether a typed value is pending; `pick_choice`, `type_choice` apply them); the TUI and the GUI only draw
  it, with the same placeholders. A past run shown has no choices, only its details.
- F1b: the selection and Follow are the view-model's (`ViewState.selected`, `follow`; `select`, `set_follow`; a run
  follows again): the TUI and the GUI move their cursor where it says, and tell it the user's choice.
- The ref field's suggestions are updated when the checkouts are read again, not only when the selection changes
  (they were missing when the selection came before the read).
- F1c: every word the TUI and the GUI show comes from `presentation` (labels, tooltips, prompts, the clean and leave
  dialogs, the TUI's keys), the same in both: the run picker, the Retry tooltip and the leave question's answers no
  longer differ between them. The profile actions are a `ProfileAction`, the resets a `Reset` applied by
  `reset_choices`; a test fails on a sentence written in a shell.
- F1d: the TUI's checkout choices are on the rows of the values they change, as in the GUI (for several checkouts,
  in rows of their own under the group's title), with where each value comes from beside it. The options of the mode
  and depth pickers no longer repeat the row's name (`default (update, recipe)`, not `mode: default (…)`), in both
  shells. The TUI's pickers show their option again after the selection changes.
- F2: Defaults replaces Recipe values: the selected checkouts are no longer edited, their choices made here taken
  back and their entries taken out of the profile being edited (a Save writes it without them), so they follow the
  recipe, then the developer's `[repos.<id>]`. Recipe values wrote the recipe's values as choices, so a saved profile
  pinned copies of them. The folder row has "workspace folder": the workspace's folder over one's own checkout of
  `[repos.<id>]`, for the session only (`[repos]` is over every profile, so no profile can say it; a Save keeps it).
- V1a: a checkout brings its submodules when asked: `Checkout.submodules` is `Submodules.NONE` (the default),
  `Submodules.ALL` or the paths of some, each with its own submodules, at the commits the ref pins and at the
  checkout's depth. Locally a clone brings them before it is put in place; `update` moves them to the new pins;
  `reset` also drops their local work; `keep` leaves them as they are; a dirty submodule is local work. In
  `describe`, the details of the TUI and GUI, the claims and the run record (`submodules`).
- V1b: the submodules of a checkout in the workflow: all through `actions/checkout`'s `submodules: recursive` (at
  `fetch-depth`, with the token); some, named by path, by a step of plain git after it (`git submodule update
  --init --recursive [--depth=N] -- <paths>`, the secret sent to github.com as a header for that command only).
- Fix: a ref, depth, mode or folder chosen just after a run, while the checkouts are read again, is shown (the rows
  were drawn with the choices of before, on a slow disk); in the TUI, a run followed step by step no longer stops
  following on its own (the tree's highlight of an earlier step, handled late, was taken for the user's choice).
- S2b: the graph. `needs` may name any step of the recipe, not only one declared before: the steps run after the
  steps they need, in the recipe's order wherever the needs allow it (a recipe already in order runs as before); a
  cycle of needs is an error before the run, naming its steps (`plan.needs.cycle`; `step.needs.order` is gone).
  `describe`, the runs and the TUI / GUI tree follow that order.
- S2b: the graph drawn. Each step in a layer one below the deepest step it needs. `describe --graph` prints the
  layers, a step per line with the steps it needs; `describe --graph mermaid` a Mermaid diagram (with `-p`: what
  the profile runs, skips, or leaves to another step). The GUI has a Graph tab beside the steps: a box per step,
  coloured by its status, an arrow per need, a click selects the step. The TUI shows the layers instead of the tree
  with `v`, coloured by status, a click on a line selects its step.
- S2c-1: build configurations, an axis of a step's actions (not of its scope: one build per project and variant).
  `Step.configurations()` (none by default); a selection keeps some (`Selection.configurations`,
  `configurations = ["debug"]` in the developer's file): a step left with none is not selected, a step without
  configurations is not filtered, a configuration no selected step has is an error. The plan says what each step
  runs: `ActionRun` (an action on its configurations, merged across selections, in the step's order;
  `describe`: `runs: build (debug, release)`); a handler reads them in `context.configurations`. A variant has
  typed parts (`Variant.platform`, enums of `domain.platform` spelled as csCMake: `Host`, `OsVersion`,
  `Architecture`, `Compiler`, `Generator` with `multi_config`); a selection's variant filters all apply: by name
  (`variants = [...]`) and by compiler (`compilers = ["gcc"]`, an unknown compiler an error). Saved profiles write
  them back. The keys of the developer's file are enums (`Table`, `ProfileKey`, `SelectKey`, `RepoKey`), shared by
  the reader and the writer.
- S2c-2: the CMake step, `CsCMakeBuild`: one csCMake project built in one variant, with csCMake's folders
  (`build/<variant>/<name>[/<configuration>]`, `install/` and `deploy/<variant>/<name>`, as claims). Its source is a
  checkout (`FromCheckout`, in `<workspace>/src/<name>`, csCMake's `src` layout; never a folder of one's own: an
  error naming the workspace's checkout, mode keep) or the project itself (`THE_PROJECT`, the `standalone` layout,
  the workspace `<project>/_csw`). Actions `run` (configure, build, install, test), `configure`, `fresh`, `clean`,
  `build` (configures first only without a cache), `install`, `test`, `delete-build`, `delete-install`, `delete`;
  they run in that order whatever a profile names (`Step.actions_in_order`), a multi-config generator configured
  once. Before the run: `cmake` / `ctest` found, the project's workspace and layout (`Handlers.checks`, a kind's
  check of its selected steps, given `Places`: the workspace and the project folder); when it runs: the source,
  csCMake in `<workspace>/csCMake`, the source's layout. Each command is printed, then run in the source folder.
  GitHub: a workflow step per command (`fresh`, `clean` and the deletes are local only). `toolbox.cscmake`: csCMake's
  naming (`variant()`, `presets()`, `build()`, `DEBUG`, `RELEASE`, ...). Also: `Step.validate_against` (a kind's rules
  across steps), `Step.deleted_by` (what a delete action deletes; the local backend does it for every kind), the
  workspace's folder names in `domain.workspace`.
- S2c-3: `describe` shows a build's settings (`BuildSetting`: source, variant, configurations, configure presets,
  build and install folders) and its state on disk (configured per configuration, installed). An action's
  configurations are in `StepStarted`, printed by the console (`> build/fmt (build: debug, release)`) and kept in the
  run record (`configurations` of the action, `runs show` prints them). The record's keys are one enum
  (`engine.run_record.RecordKey`), shared by the writer and `engine.history`; `RunState` and `StepOutcome` moved to
  `engine.run_record`. A checkout's settings by name: `CheckoutSetting`, the same names in the record, the
  developer's file (`RepoKey`) and the choices.
- S2d: the smoke recipe builds for real: three tiny csCMake projects (`smokeA` <- `smokeB` <- `smokeApp`, in
  `tests/smoke/projects`) published to local bare repositories, checked out in `<workspace>/src` with csCMake's
  checkout, built in this host's variant, each after the one it needs (profiles `builds` and `build-all-debug`). A
  test builds the chain (`slow`, `git`, Linux); the `requires(...)` test marker skips a test without its tools,
  except under `--run-all`.
- S2e-1: the UIs and the builds. When the selection has steps with configurations, a toggle per configuration
  above the actions (on by default, for the session): retry and the actions run on those on (none on: refused). A
  build's details show its settings and its state on disk (configured per configuration, installed), read when the
  window opens, after a run and after a clean. The TUI's actions wrap in rows of five. The smoke recipe lists its
  checkouts before its builds: the tree shows one group of each. `delete-build` on some of the configurations of a
  multi-config build is refused before the run (`cscmake.delete.shared`: its one build folder holds them all; `clean`
  removes what one configuration built), by a new per-action rule of the plan (`Step.validate_run`). The confirmation
  of a destructive action names its configurations and what it deletes (`build/fmt [<variant>] (delete-build on
  debug; deletes build/<variant>/fmt/debug)`), on the command line and in the UIs.
- S2e-2: composing profiles from the UIs. The Profile menu saves the selection as a new profile (each step its
  default action, on the configurations that are on, with the choices made here for its checkouts), and adds the
  selection to or removes it from one's own profile: the change is shown at once and is not saved until Save, like
  the other choices (Discard drops it; another profile too). A step selected by a tag, a group or every step is not
  removed (refused, with a hint: edit that selection, or save the selection as a profile); a step selected by its id
  in more variants is removed from one, the selection keeping the others (`variants = [...]` when saved). A profile
  that would run nothing is refused.
- S2e-3: the workspace clean has csCMake's areas: `clean build`, `clean install`, `clean deploy` (the CLI and the
  Clean menu of the UIs), each alone; checkouts are looked for in `src` and `all` only (a git folder in a build, a
  CMake download, is output like the rest). In the UIs a clean moves its places aside at once (the workspace can be
  used again, a build's state on disk is read again) and deletes them on a thread; a place not deleted is a notice,
  deleted by the next clean of its area (`engine.clean.move_aside_plan` / `delete_aside`).
- S2e-4a: the tree shows what runs. A step's runs column (the GUI's second column, the TUI's line) says what the
  plan does with it: its actions and configurations (`build, install · debug, release`), or why it does not run
  (`not in the profile`, `done by ...`); before a run, a step that runs is drawn plainly, the others dimmed. A group
  line counts what runs (`checkout  11 steps · 4 run`). "Only what runs" (a button in the GUI, a box and `o` in the
  TUI) hides the rest; a selection hidden moves to the first step shown.
- S2e-4b: the profile editor, a window of its own (the TUI a screen): Profile ▸ Edit… (one's own profile) and New…
  (a copy of the current profile, the recipe's too, named by Save as…). Left the recipe: its groups, steps,
  variants and tags, a filter, each line marked with how much of it the profile runs (● ◐ ○) and the wider
  selection running it (`(tag 'libs')`); more lines can be picked at once (the TUI: space). Right the profile's
  selections as its file has them, a tag one entry, each over the recipe's lines it runs, drawn as on the left.
  Add (`a`) puts the lines picked in the profile (groups, steps, steps in one variant, tags); Remove (`r`) takes the
  picked selection out, whole; picking one highlights its steps on the left and shows its actions, configurations
  and variants as checkboxes. Save or Save as…; Cancel drops it all (asked first). The checkout choices stay with
  the main window. It replaces S2e-2's menu entries (Add / Remove the selection, Save the selection as…).
- S2f-1: the workspace on another disk. `workspace = "/mnt/big/<project>"` in `cs-workspace.local.toml` (relative:
  to the project folder; `~` expanded) makes `<project>/_csw` a link to that folder (a symlink; a junction on
  Windows), made before any command; the commands keep using `<project>/_csw` (csCMake's presets, `open-code` need
  nothing). A link to another folder is moved (said, the old folder left as it is); an empty `_csw` is replaced; a
  `_csw` with content is refused (hint: move its content there). `--workspace` still names a folder of its own, no
  link. A `.gitignore` must say `/_csw` (`_csw/` misses a link): the project template's.
- S2f-2a: a workspace knows its project. Opening a project records its script in the workspace
  (`.csorchestrator/recipe.json`); `--workspace <folder>` without `--recipe` opens the project the workspace was
  made from; a folder that is no workspace, or whose project script is gone, is an error saying so. A workspace of
  another project is refused (hint: another workspace, or `clean all --history`); one whose project script is gone
  (the project moved) is taken over, said. The UIs remember the projects opened (`recent.json` in csorchestrator's
  folder of the developer's files: `~/.config/csorchestrator`, `~/Library/Application Support/csorchestrator`,
  `%APPDATA%\csorchestrator`, or `$CSORCHESTRATOR_CONFIG_DIR`), the last 10, for the start screen to come.
- S2f-2b: the start screen. `csorchestrator tui` / `gui` without a project (no `--recipe`, no `--workspace`) start
  on it: the recent projects (the first one that can be opened picked; one whose script is gone dimmed), a project
  script opened (in its `_csw`, or in a workspace folder given), a workspace opened alone, an entry forgotten; a
  failure is shown there. The GUI's File menu: Open… (the start dialog) and Open recent; the TUI's `ctrl+o` goes
  back to the start screen. Another project is refused while a run goes on; choices not saved are asked about
  first.
- S2f-3: the workspace moved from the CLI and the UIs. `csorchestrator workspace` says where it is; `workspace --to
  <folder>` / `--home` moves it to another folder (empty, or new) or back in the project folder. A move starts the
  workspace afresh: what it holds is deleted (as `clean all --history`: builds hold absolute paths, nothing is
  carried), the plan shown and asked first (`--yes`), a checkout with local work stopping it unless named
  (`--discard PATH`); then `_csw` is linked there and `cs-workspace.local.toml` says the new place (`workspace =`
  written or taken out, every other line kept). The GUI: File ▸ Workspace (where it is, Move to another folder…,
  Back in the project folder); the TUI: `w`. Done on a thread, every command refused meanwhile; a workspace given
  with `--workspace` is not moved.
- S2h: a usability pass of the UIs, on a recipe as large as tpbl's and at real sizes (GUI 1280×720 / 1920×1080, TUI
  100×30 / 200×60). Variants by their short names in the trees, the logs and the profile editor (the parts that
  differ between the recipe's variants, defaults left out: `linux-ubuntu24.04-gcc-ninja`; the full id in the
  details). GUI: a step's actions and the editor's checkboxes wrap instead of widening the window (the editor fits
  1280×720); the step names never cut. TUI: the keys move in the steps from the start (the focus was on the profile
  picker); a compact bar, problems pane and buttons, so 100×30 is usable; the action buttons in as many columns as
  fit; the footer's keys shorter (the quiet ones in the palette); `p` goes into the problems (again: hides them);
  the focus given back after a run. Both: an untouched New… editor closes without a question; a plan of a large
  recipe checked about twice as fast. Opt-in tests `pytest --run=usability` drive both UIs by mouse and keys and
  save screenshots (`$CSORCHESTRATOR_SHOTS`).
- S2i: the folders of the project and of a step opened from the UIs. GUI: File ▸ Open a folder (the project, the
  workspace) and a step's Open ▾ (a checkout's sources; a build's sources, build folder per configuration, install,
  deploy; the folders another step writes), each in the file manager, a terminal (the project's `.venv` active), VS
  Code (the repository's own `open-code.sh` / `.ps1` with the build's variant as its filter, else `code`) or the
  IDE file the generator left in a build folder (`.sln`, `.slnx`, `.xcodeproj`), or its path copied. Only the tools
  found on the host are offered; a folder not there yet offers only its path. The programs start on their own,
  never waited for. TUI: `y` copies a path (the terminal may be remote: it opens nothing).
- S2g-1: a build of a project that sets values of its own in `cscmake-project-setup` (a fork of a third-party
  library: its options, the macOS deployment target) instead of including a csCMake layout: its layout is csCMake's
  with the same `CSCMAKE_WORKSPACE_ROOT` and build folder names (`${sourceParentDir}/..`: `src`). The tpbl preview
  (`samples/tpbl_preview`) checks out csCMake and the six forks of its two chains on their `src` branch and builds
  them in this host's variant.
- S2g-2: `csorchestrator generate github [-p PROFILE] [-o FILE|-]` writes the GitHub Actions workflow of a profile
  (`.github/workflows/<recipe>.yml` by default), offline, from the recipe alone: the developer's
  `cs-workspace.local.toml` is not read (one of its profiles is refused). One job, a matrix entry per variant
  (Linux first, then macOS, Windows) with the GitHub-hosted runner of the variant (Ubuntu x64 / arm64, macOS arm64,
  Windows with the variant's Visual Studio; the Visual Studio developer environment set up where a Ninja build on
  Windows needs it), so the workflow grows with the steps, not with the variants. Its steps: the checkouts
  (`actions/checkout`), then a step per command of each build (`build/fmt: configure debug`, `build/fmt: build
  debug`, `build/fmt: test release`: what failed, and its time, in GitHub's view; a multi-config generator configures
  once, `configure`), shared by every variant; a step not every variant has runs under an `if` (`matrix.multi_config`
  for the configures). Native steps only: nothing of csorchestrator runs on the runner. When it runs: the recipe's
  `triggers` (push to branches, only on some paths; a schedule), always on demand. A header says it is generated;
  `--check` exits 3 when the file was out of date (a pre-commit hook). A variant GitHub has no runner for is an
  error. csorchestrator's own `smoke-github` workflow (`tests/github_smoke`: csCMake, eigen3, fmt, fmt-eigen in four
  variants) is generated so, regenerated by a pre-commit hook, and runs when it changes, weekly, and on demand.
- S2g-2c: a build runs its configurations phase by phase by default (configure, then build, install, test each in
  turn over every configuration: every compile error before the time of the tests), locally and in the workflow alike;
  `cscmake.build(..., order=BuildOrder.BY_CONFIGURATION)` finishes one configuration before the next. Its order is
  among a build's settings.
- S2g-3: the project API, its first part (`csorchestrator.api.project`): a recipe written as repositories and their
  relations, compiled to the steps there are and mixable with steps written by hand:

  ```python
  p = Project("libs", variants=(linux_gcc, windows_vs), git="https://github.com/me")
  p.repo("csCMake", ref="v1.4.0", folder=cscmake.FOLDER)
  eigen = p.repo("eigen3", ref="v5.0.1").build(CsCMake(RELEASE)).publish(Package.HEADERS)
  fmt = p.repo("fmt", ref="v12.2.1").build(CsCMake(DEBUG, RELEASE)).publish()
  p.repo("fmt-eigen", ref="main").build(CsCMake(RELEASE)).depends_on(eigen, fmt).publish(Package.HEADERS)
  return p.recipe()
  ```

  A checkout per repository (`src/<name>`, or its `folder`), per variant a build of each built one, after what it
  depends on. The builder is named (`CsCMake(*configurations, order=)`, other kinds to come); it says which workspace
  folders its builds need, and the repositories there become their needs: csCMake is a repository like any other,
  checked out in `csCMake/`. A mistake (a repository declared or built twice, a dependency on another project's or on
  one not built, a cycle, no repository where a builder needs one) is an error before the run. What is published is
  recorded in the recipe (`Recipe.published`); the release comes with the release store.
- S2g-4b: a command whose output stops being read (`describe | head`) ends quietly with exit code 141, as the shell's
  tools; it was an internal error with a bug report.
- S4a-c: a run builds only the variants that run on this host. The host is probed (OS and version, architecture,
  the machine, e.g. a Jetson Orin, the compilers and CMake generators installed). In a family of variants, one made
  for this machine (`orin`) runs instead of the generic one. The other variants' steps are skipped, with why. `describe`
  lists which variants run here and why each other does not. `run` and `describe -p` take `--variant NAME|COMPILER`
  (repeatable) to build only some of them.
  The GUI's Variants tab (next to Steps and Graph) and the TUI's Variants panel (`a`, instead of the tree) list every
  variant of the recipe: a toggle for those that run here (for the session; the profile is not changed), why the
  others do not, the steps of each and how its run goes.
  The step tree draws only the variants that are on: a step id with several variants is one collapsed line that
  sums them up (`build/fmt  2 variants · 2 run`), opened when the run follows one of them; a group counts only the
  steps drawn.
- A plan, and a redraw of the UIs, grow with the recipe instead of its square: a recipe of 442 steps (20 variants) is
  planned in 0.1 s instead of 1.7 s, and a variant toggled in the GUI is drawn in about 0.1 s instead of 4-5 s.
- The graph is the graph of the repositories, not of the steps: a node per repository (its checkout and its builds, in
  every variant; a step that is neither, its own), an arrow where one depends on another (none implied by a longer
  path). The node every other one depends on (csCMake) is a note above (`* = csCMake`); the repositories with no
  dependency either way are apart, under the graph, or left out (the GUI's and the TUI's Only dependencies,
  `describe --graph --dependencies-only`, also with `mermaid`). The GUI's boxes name their dependencies both ways in
  their tooltip; the selected one's arrows are bold; a click selects a box's steps. third_party_base_libs: 22 nodes,
  7 arrows (it was 442 boxes; its Mermaid diagram, past Mermaid's limits, is 1 KB).
- S4d: `cscmake.default_variants(host=None)`, the variants a project builds unless it says otherwise (the 20 of
  Ubuntu 22.04 / 24.04 / 26.04, Windows and macOS; those of one OS when given): a recipe lists them all, and a run
  keeps those of this host. The smoke recipe builds its projects in the default variants of its OS, in each of the
  projects' configurations (a multi-config build configures every one of them: its needs must be installed in each).
- S4e: `cscmake.orin_variants()`, NVIDIA Jetson Orin (AGX, NX, Nano) on Ubuntu 22.04 (JetPack 6) and 24.04 (JetPack
  7.2), gcc and clang, for a recipe to add to the default ones (csCMake 1.4.0's `orin` presets). On an Orin the
  `orin` variants run, and their generic twins run too when chosen, off by default (`describe`: "off by default, run
  when chosen"; `--variant <name>`, or the Variants tab's toggle): generic and orin side by side, e.g. to compare
  them. A compiler given to `--variant` chooses its variants of the default.
  `generate github` builds an `orin` variant on the arm64 image of its Ubuntu (`ubuntu-22.04-arm`,
  `ubuntu-24.04-arm`), tests included: those machines have the Orin's instructions. The GitHub smoke workflow builds
  one (csCMake `v1.4.0-rc2`).
- S3a: `Repo.depends_on(..., use=Use.TEST)`: a dependency for a repository's tests only (Catch2), built first as any
  other, not one its consumers need (`Use.BUILD`, the default: they need it too, transitively), so it need not be
  published; one call per use. A published repository built against one that is not is an error when the recipe is
  made.
- S3b: each variant makes its part of a release, in the workspace's `release/<variant>`, with steps tagged
  `release` (`-p` a profile with `tag:release` to make them again from the installs):
  - `package/<repo>`, after the repository's build, per published repository: its install folder as a tar.gz
    (`<project>-<version>-<repo>-<its version>-<variant>.tar.gz`, the same bytes for the same files), its version
    (the CMake version file it installs), its configurations (each the build declares must be installed), its
    sha256, beside the archive (`<archive's name>.csOrchestratorPackage`). Each file names its format's version
    inside (`schema`). A headers package is made once per system, by the system's first variant (`-<system>.tar.gz`);
  - `release-manifest`, after the variant's packages: its part of the release manifest, its record
    (`<project>-<version>-<variant>.csOrchestratorManifestPart`): the packages, each repository's ref, commit and local changes,
    when and with which csorchestrator and csCMake it was built. Not drawn in the graph.

  The packages in the group `package` (one row in the tree); a step of several variants alone at the top of the tree
  (`release-manifest`) is drawn bold, as a group is. A package whose CMake files give a wrong version (or
  none) is given its own: `.publish(version="5.1.0")`. A project that publishes needs a version:
  `Project(..., version="1.2.0")`. The GitHub workflow does not make them yet (S3f).
- S3c: the release, in the workspace: the `release` step, after every variant's `release-manifest`, merges the parts
  it finds into `<workspace>/release/<project>-<version>/`: the manifest (`<project>-<version>.csOrchestratorManifest`)
  and the archives, flat, the files of a GitHub release's assets; made again whole each time. Every check of the
  merge runs (one version per package, one commit per repository, every package in every variant, each archive's
  sha256); the variants not built here are a warning (a partial release). No folder outside the workspace: copying
  the release elsewhere is the developer's. A common step that needs the id of the variants' steps runs after every
  one of them. A project whose `<project>-<version>` is a variant's name is refused.
- S3d: providers, the releases of other projects a recipe builds against. `tpl = p.provider("third_party_base_libs",
  version="1.0.0")`; a repository depends on its packages as on repositories: `depends_on(core, tpl["fmt", "eigen3"])`
  or `tpl.package(...)`, `use=Use.TEST` too. Per variant a `provide/<provider>` step (group `provide`, tag `provide`),
  before the builds that use it: the packages named and those they depend on (from the release's manifest), unpacked
  into `<workspace>/libs/<variant>/<package>` (csCMake's `CMAKE_PREFIX_PATH`). The release's variant: the consumer's,
  else its generic twin (an `orin` build takes the generic package); a headers package, the one of its system. Checked
  before anything is unpacked, every problem at once, each naming its package: the release and its version, the
  variant, each package, each archive's sha256. One line per
  package (its version, configurations, where from); a package already unpacked from the same archive is left.
  Where the release is, for now: a folder of this machine, `[providers.<name>] folder = "..."` in
  `cs-workspace.local.toml` (a warning in every run; a generated workflow never has it); the download of a GitHub
  release with S3g.
- S3e: provider chains. A release's manifest records its providers (name, version), the provider packages each
  package is built against, and each variant's platform. One `provide` step per variant (instead of one per provider)
  resolves the whole chain: a provider's providers are reached recursively, each in the version its consumer's release
  names; two versions of one provider (the recipe's against the chain's, or two paths) are refused, each trail named;
  a package reached by several paths is unpacked once; one package name in two providers is refused. A provider's
  variant: the consumer's own, else the most compatible one (same OS, version and architecture; its architecture
  variant, else generic; a compiler of the same C++ library: gcc / clang on Linux, MSVC / clang-cl, an older MSVC for a
  newer one; any generator), or the recipe's choice: `p.provider("csqt6", version=..., variant=function)`, the
  provider's variants for one of the project, best first; declaring a provider reached only through the chain sets its
  version and its variant there. The run says, per provider, the variant picked, why (this variant; the most
  compatible, with each difference; the recipe's choice) and the trail that reached it (`csqt6 6.11.1: <variant> (the
  most compatible: another compiler), from the recipe -> csfoundation 0.1.0 (csVisOpenGL)`), then a line per package.
  Every provider of the chain needs its `[providers.<name>] folder` until S3g; a declared provider nothing reaches and
  a folder no provider reaches are warnings.
- csCMake in `<workspace>/src/csCMake`, a checkout as any other (csCMake v1.4.0-rc3: its `src` layout finds csCMake
  beside the project, its `standalone` layout in the workspace's `src/`): `p.repo("csCMake", ref=...)` needs no
  `folder=`. The `sibling` layout is not one csCMake has anymore.
- S3e follow-ups: the order in which a provider's variant's differences are avoided is the recipe's:
  `Project(..., avoid=(Difference.COMPILER,))` takes the same compiler before the machine's own code (by default the
  machine's own code first: an `orin` clang build takes the `orin` gcc package before the generic clang one); the
  provide step's settings show it. Each provider's variant that is not the consumer's own is an info of the provide
  step (`provide.picked`: the variant, why, the trail), listed with its diagnostics in the GUI and the TUI.
- A summary of the providers' variants taken that are not exact, for a recipe with providers: the GUI's Providers tab
  (a row per pick: the variant, why, what was taken, from where; their count in the tab's name, `Providers [2]`; a
  click selects the provide step), the TUI's Providers panel (`n`).
- `api.project.standard_profiles()`: the profiles of every project, by its steps' tags (`StandardProfile`):
  `checkout`, `checkout-build` (with the providers), `build` (the providers and the builds of the sources as they
  are), `release`; `p.recipe(profiles=standard_profiles())`. The tpbl preview uses them.
- S3f: releases on GitHub, up to the files of one. The workflow of `generate github` makes each variant's packages and
  record and uploads them (an artifact named as the variant, kept 7 days); a `release` job, after every variant's,
  merges them and uploads `<project>-<version>`, the manifest and the archives. Strict
  there: every variant, no local changes; a profile that makes the part of some variants only is refused when it is
  generated.
  - `csorchestrator-ci package | record | release`: csorchestrator's own work in a release as a command, every value on
    its line. The workflow is the recipe whole: neither the recipe nor the project is read on the runner; the
    checkouts, the builds and the tests stay the tools' own commands. The command loads the data of a release and git
    only (the layer `csorchestrator.ci`), and the local steps run the same code.
  - The csorchestrator a workflow installs, for that command: the released one that generates it, else the recipe's,
    `p.recipe(csorchestrator=FromGit("<tag or branch>"))` (needed while it is a development version); after the
    builds, and only in a workflow with a release.
  - On a runner the workspace is `_csw` in the project's checkout, as on a developer's machine (it was the job's
    folder): every path of a generated workflow changes.
  - A record made of a source with local changes names the files (in what its step says): on GitHub, files the build
    wrote in the source.
  - A headers package is one step, run in the variants that make it (`if: matrix.headers`, the system they make it
    for).
  - The steps say what they do: `Checkout fmt (v12.2.1)`, `fmt: configure (multi-config)` and `fmt: configure debug
    (single-config)` (the other kind's is skipped), `Set up Python`, `Install csorchestrator (v1.0.0)`, `Package
    eigen3 (headers)`, `Write variant manifest` (one step for every variant: the packages made there), `Upload
    artifact <variant>`; the job `Assemble release`, which checks that no package is missing.
- S3g, first part: a provider's GitHub release is downloaded, on a developer's machine. A provider without a
  `[providers.<name>] folder` comes from the release of its tag `v<version>`, in its repository beside the project's
  (`<git>/<name>`, public): its manifest, then the archives needed, into `<workspace>/downloads/<project>-<version>`, the
  files as in the release. Each archive is checked against the manifest's sha256; what is there and right is not
  downloaded again (no network). Tried again when the network or the server fails for a moment; a file is there whole or
  not at all; a stop stops it. `clean downloads` empties them.
- S3g, second part: a generated workflow downloads the providers' packages too. One step for every variant, `Download
  packages of csqt6 6.11.1, ...`, before the builds: `csorchestrator-ci provide`, what each variant takes written in
  the step (`CSORCHESTRATOR_PROVIDERS`); the same chain, choice of variant, checks and lines as on a developer's
  machine. It needs csorchestrator, so in a project with providers Python and csorchestrator are set up before the
  builds. A provider without a release the runner can download fails the job before anything is built.
- A generated workflow publishes its release when its tag is pushed (below: candidates and finals), with the manifest
  and the archives (`gh release create`). In any other run the jobs that publish are skipped; they are the only ones
  that can write in the repository, and a release already there is never changed. `Triggers(release_tag=False)` in the
  recipe: no such jobs, the release stays an artifact of the run.
- S5, system packages: a repository says the packages of Ubuntu it needs, `repo.system(apt=["libomp-dev"],
  when=On(compiler=Compiler.CLANG))`, and its consumers get them too: they are in the release manifest, followed through
  the chain of providers for the packages taken. `when`: the builds they are for, by compiler, Ubuntu version,
  architecture and its variant (every field said, each one value or several), matched against the consumer's variant. Not passed on: `use=Use.BUILD_ONLY`
  (to build it) and `use=Use.TEST`. On a developer's machine the step `system` of each Linux variant only looks, before
  anything else runs (no checkout, no package downloaded: the providers' manifests are enough), and stops the run with
  one `sudo apt-get install -y ...` to copy, of all that is missing for every variant of the run; in a generated
  workflow `Install system packages` installs them before the builds (`csorchestrator-ci system`).
- A failed run ends, on the command line, with the errors of the steps that failed, after the skipped ones.
- `Use.BUILD_ONLY` for `depends_on` too: a repository or a provider's package needed to build another, which its
  consumers do not need.
- Projects on csCMake's `-short` layouts are built: `CsCMake(DEBUG, RELEASE, folders=BuildFolders.SHORT)` for a
  repository on `src-short` (the project itself: `standalone-short`). Its build folder has the variant's short name
  (`build/v1lu24.04x64ggdn/<name>`, clear of the path length limit of Windows), its install folder the id. The recipe
  and the project's layout must agree, else the build does not start.
- S5, the quality checks of csCMake: `CsCMake(DEBUG, RELEASE, checks=(Check.TIDY, Check.COVERAGE, Check.SANITIZE))`
  (`domain.quality.Check`), after the builds, in the Linux Clang variants on Ninja Multi-Config.
  - A check named must run: one the project's build does not have is an error before any runs, as a recipe without a
    variant that can run it. One the project has and the recipe does not name is a warning.
  - A generated workflow runs them in one job, Ubuntu 24.04 x64 (else the first variant that can): every check, of every
    repository, even after a failed one; none after a failed build. A failed check fails the job, so the release. The
    results are in the job's summary, the coverage report is an artifact.
  - On a developer's machine `all` leaves them out: `run -p quality` runs them on what is built.
  - clang-tidy is the version the project pins (`clang-tidy==<version>` in its `pyproject.toml`), from its `.venv` or
    the `PATH`; a run without it stops before anything else, with the command to install it.
- D1, deployments in a release: `repo.deployment("app")` names a deployment of a repository's csCMake build
  (`cs_deployment(app ...)`), released with or without a package of the repository (an application).
  - Step `deployment/<name>` in every variant: an archive per configuration the deployment is made in (its `CONFIGS`,
    of those built), `<project>-<version>-[<repository>-]<name>-<configuration>-<variant>`, a `.zip` on Windows, else a
    `.tar.gz`, its files in a folder of that name. In a generated workflow: `csorchestrator-ci deployment`.
  - The manifest lists the deployments, with their archives' sha256; a variant without one is an error. The projects
    building against the release ignore them.
  - One the recipe names and the build does not have is an error; one a build makes and the recipe does not name is a
    warning.
- D2, smoke tests of a deployment: `repo.deployment("app").smoke("bin/app", "--smoke")` starts a program of the
  deployment, extracted from its archive in a temporary folder, in an empty folder with a clean environment, in every
  configuration it is made in. It passes when it ends in time (`timeout=`, 120 s) with the exit code 0 (`exit_code=`;
  `None`: any) and the assessor, if any, finds nothing wrong; a failure says the files the deployment ships.
  - `requires=`: what it needs beside the deployment, one or several in a tuple (`toolbox.smoke`): `env(NAME="value")`,
    `files("tests/data/x.json")` (of the project, copied), `apt("package")`; the packages of the deployment's
    `system-requirements.txt` always. On a runner they are installed; on a developer's machine the test stops before the
    program starts, with the command to install what is missing.
  - `{folder}`, `{files}` and `{out}` in the arguments and in the environment: the deployment, the files required, the
    empty folder it is started in.
  - `assessor=Assessor("tests/assess.py", "function")`: a function of the project's, in a file of its own, given a
    `csorchestrator.ci.smoke.SmokeRun` (exit code, output, folders), that returns what is wrong, a list of texts.
  - `on={Host.WINDOWS: None}`: not run there (or another program and arguments); `name=` from the second test on;
    `clean_environment=False`: the caller's environment.
  - In a generated workflow always (`csorchestrator-ci smoke`), after the variant's archives are uploaded: a failure
    fails the job, so the release. On a developer's machine on request: the standard profile `smoke` makes the archives
    and runs the tests.
- D3, a GUI in a smoke test, and common assessors (`toolbox.smoke`). Requirements: `display()` (the session's screen; a
  virtual X server on a Linux runner or without a session), `software_opengl(library)` (Mesa's next to the program, on a
  Windows runner), `runner_env(...)` (variables on GitHub only), and `qt_gui()`, made of them. Assessors without a file of
  the project: `output_has(text)`, `file_written(name)`, `opengl(major, minor)`; `assessor=` takes one or several, all
  asked. `csorchestrator.ci.smoke` has the same checks, and `exit_code`, for an assessor of the project to call.
- Builds by the recipe's own commands (first use: Qt): `.build(Commands(function))` (`toolbox.commands`), the function
  giving a variant's commands, `prepare`, `configure`, `build`, `install`, `test`; in their words `{source}`, `{build}`,
  `{install}` and `{project}` are the folders. No shell reads them; in a generated workflow a step each.
- `p.recipe(free_disk_space=True)`: the runners of a generated workflow first delete what a build does not use (Linux,
  macOS).
- A version with a build level of one's own (`6.12.0-cs.1`) is published as a final release, not a pre-release.
- csorchestrator's icon, a conductor with a score: the GUI's windows, the taskbar on Windows and the start dialog, the
  README. Its sources are in `assets/` (two SVGs, the one for small sizes without the score); `assets/render.py`
  renders the PNG files.
- One palette for the GUI and the TUI (`application/palette.py`): a blue of the cscosine logo's hue for what is
  selected, a colour per meaning (running, succeeded, failed, warning, changed), each readable on a light and on a dark
  background. The GUI follows the desktop; the TUI has a dark and a light theme of its own (`ctrl+p` to change).
- A final release is a release candidate promoted, never a new build. A recipe says the final version only
  (`version="1.2.0"`; one with `-rc…` is an error), and the tags say the rest, on the same commit:
  - `v1.2.0-rc1` builds, tests and publishes a pre-release, its archives and manifest named `1.2.0-rc1`.
  - `v1.2.0` builds nothing: it publishes the files of the last candidate published on that commit, under the final
    version, its manifest with `promoted_from`. No candidate there: the job says which tag to push, and runs again.
  - A provider that was a candidate in the build (`0.2.0-rc2`) is its final (`0.2.0`) in the manifest; not released
    yet, or promoted from another candidate: an error that says what to release first.
  - Any other `v*` tag fails in seconds, before any build, with the project's version and its tags.
  - A release of this machine (`[providers.<name>] folder`) is of the final version, and stands in for any candidate
    of it the recipe names.
- The jobs GitHub has no runner for (macOS, mostly) are run again by themselves. `generate github` writes a second
  workflow beside the first, `<name>-retry.yml`, and `--check` checks both (`-o FILE`: `FILE` and `FILE-retry`; `-o -`:
  the workflow alone). When a run ends, and by a timer, it starts again the failed runs of the last two days where jobs
  had no runner and nothing else failed; what passed is kept. Never a run with a real failure, one cancelled by someone,
  or one with a newer run. On by default, 3 times at most, the timer every hour:
  `p.recipe(retry=Retry(times=5, every=Every.HOURS_2))`; `retry=None` turns it off (a file left there is reported);
  `Retry(also=(WatchedWorkflow(name="CI", file="ci.yml", gate="ci-ok"),))` covers workflows written by hand too
  (`csorchestrator.backends.github_retry`). GitHub reads it from the default branch only.
- `depends_on(contrib, use=Use.SOURCE)`: a build that reads the sources of another repository, one without a build of
  its own (OpenCV's extra modules, `opencv_contrib`). Its checkout is there first, in the graph and in the manifest's
  sources; the consumers need nothing of it.
- The report of a run in Markdown, to paste in an issue or a message: the result, what failed first with its errors,
  hints and the last 30 lines of its output, the warnings, the table of the steps. `run --markdown FILE` writes it when
  the run ends, however it ends; `runs show [ID] --markdown` prints that of a saved run; in the GUI, the Report menu,
  in File and beside the run picker: "Copy as Markdown", "Save as Markdown…", for the run shown.
- Software of the system no package manager gives at the version needed (CUDA), with the project's own scripts:
  `repo.system(software=[SystemSoftware("CUDA", "13.3.1", linux=Scripts(check=..., install=...), windows=Scripts(...))])`
  (`csorchestrator.domain.system`), with `when=` and `use=` as for `apt`. Bash on Linux and macOS, PowerShell on Windows.
  The check ends with 0 when that very version is there, and its last line says what it found.
  - On a runner: checked, installed when it is not there, checked again; tried three times, as downloads fail.
  - On a developer's machine: only checked, before anything else runs. What is missing is said with what was found, and
    the install script is written in `<workspace>/.csorchestrator/system/`, with the command to run it.
  - In the release's manifest, so its consumers check and install the same. Two versions of one software in a build are
    an error. Releases made before are read as they are.
  - The step `system` is in every variant of a project with providers, Windows and macOS too; in a generated workflow it
    is `Install what the builds need of the system`: regenerate the workflow.
- On GitHub, the page of a run says what it released: a table in the summary of the job that assembles the release, or
  promotes it, with the packages (version, ref and commit, configurations, where built), the deployments, the providers
  and the variants. A smoke test that fails says why in its own job's summary. The workflows do not change.
- The page of a GitHub release, a candidate's or a final's, says first what to download to run it (the deployments: a link per
  system and architecture, to the first build of the recipe's variants for it; the other compilers' folded below), then the
  same table: regenerate the workflow. A README links `releases/latest`, with no version in it.
- A release made by a newer csorchestrator is read as far as it goes: a variant of a platform not known here (a new
  Ubuntu) is left out, the others are used; before, the whole release was refused. A kind of system need not known here is
  an error that says to update csorchestrator; before, it was ignored.
- The manifest says where each source comes from (`url`): `qt6` is `https://github.com/qt/qt5`.
- A recipe imports from one module, `csorchestrator.api`, stable in 1.x with its helpers `cscmake`, `commands` and
  `smoke`; the other modules, the steps, extensions, rules and profiles written by hand, and `csorchestrator-ci` may
  change in any version. An assessor of a smoke test imports `SmokeRun` from it.
- `p.recipe()` has the standard profiles; `profiles=` is for others, in their place.
- Without `--recipe`, the command line takes the project script of the current folder, when it has exactly one
  `*_project.py`: `csorchestrator run`, `csorchestrator gui`.
- `--variant` takes the name of a variant; the variants of a compiler are `--compiler gcc`. Each is repeatable, and
  together they add up.
- The error of a git command that fails is the line that says why: `Permission denied (publickey)`, where it was the last one,
  `and the repository exists.`
- Fixed: the generated workflow of a project built in place (`self_repo`) looked for its build and install in a folder
  named as the one it was generated in, a worktree's for example, not as the repository: regenerate the workflow.
- The documentation, at <https://cscosine.github.io/csorchestrator/>, with a [user guide](docs/user-guide.md): build a
  project, work on one of its libraries, write a recipe, make a release.

## v0.1.5 (2026-12-02)

- Same code as v0.1.4: a fixed test (its fixture wrote text, `\r\n` on Windows), so that the release has a green CI on
  every platform. Nothing to change in a project; v0.1.4 stays valid.

## v0.1.4 (2026-12-02)

- **Fixed: every release archive stored its files several times.** The archive of a library added each folder with
  all its content, then each file again: a file N folders deep was stored N times (csCore: 878 entries for 193
  paths). Each path is now stored once, symlinks as symlinks (the links of the shared libraries and of the macOS
  frameworks) and hard links as hard links, as before: the archives extract to the same folder and are much smaller
  (Qt 6.12.0, Linux x64: 92 MiB instead of 323 MiB). Nothing to change in a project: its next release has the
  smaller archives.

## v0.1.3 (2026-12-01)

- **New: quality checks of csCMake builds.** `check_repos_quality(orchestrator, base_target_dir, repos, variants=...)`,
  after `build_repos`, runs each check the build lists in its `cscmake-checks.json` (csCMake 1.3.0 or newer: `tidy`,
  `coverage`, `sanitize`) through its workflow preset `workflow-<variant>-<check>`, in the chosen variants only
  (default `get_default_quality_context_list()`: Ubuntu 24.04 x64 Clang Ninja Multi-Config;
  `get_quality_context_list()`: every Linux Clang variant). `check_self=True` also checks the project's own build
  (an application), before the repositories.
  - Every check runs, of every repository, even after a failed one; never after a failed build. A failed check fails
    the job, so the release.
  - The job summary has one line per check with its summary, and the errors of clang-tidy (at most 50); the coverage
    report is an artifact.
  - The quality phase first makes the project's `.venv` (`./setup.sh`, the step `StepProjectVenv`); clang-tidy is
    only the version the project pins, from that `.venv` (or `PATH` when it is that version).
  - The logic is portable (`csorchestratorsdk`): the same locally and in CI.
- **New:** the upload-artifact steps take an optional `if` and `if-no-files-found`.

## v0.1.2 (2026-11-23)

- **Removed: the check of `base_target_dir` against a standalone csCMake layout** (added in 0.1.1). It ran on local
  runs only and put csCMake knowledge in the generic CMake step. A recipe gives its folders (e.g. `_csw`) itself, as
  before 0.1.1.

## v0.1.1 (2026-11-23)

- **New: the Claude Code plugin `csorchestrator`** (`agent-plugin/`, the `cscosine` marketplace), with the skill
  `csorchestrator-usage` for the projects using csorchestrator.
- **New:** a local run stops before configuring a project whose `csCMakeProjectSetup.json` declares a standalone
  csCMake layout in another folder than the recipe's `base_target_dir` (removed again in 0.1.2). The examples use
  `_csw`, the standalone workspace of csCMake 1.1.0.
- The README's stale names and example fixed.

## v0.1.0 (2026-11-22)

The first release. A project describes its build in one Python script (`create_orchestrator()`), and csorchestrator:

- validates it and runs it locally (`csorchestrator run`, or the script itself), over an execution matrix of
  operating system × architecture × compiler / generator (the csCMake variants);
- generates its GitHub Actions workflow (`generate-github-workflow`): the matrix job, a release job on tags, the
  weekly schedule, and the portable SDK (`csorchestratorsdk`) copied next to the script;
- recipes for the usual steps: checking out repositories, building them with their CMake workflow presets, using the
  releases of other projects (providers) through their manifests, creating the archives and the release with its
  `*.csOrchestratorManifest`, deployments and their smoke runs (GUI applications too);
- reports to the console and as markdown (`--markdown`).
