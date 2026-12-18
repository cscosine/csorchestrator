# Changelog

The changes of each csorchestrator release that matter to the projects using it. Releases: the tags of this
repository (`vX.Y.Z`, release candidates `vX.Y.Z-rcN`); `stable` is the last final. A project chooses its version
with the `csorchestrator_version` answer of its template.

## v1.1.0 (unreleased)

- **A smoke test runs a second time, on a clean machine**: the archive with only the system, and what the deployment says
  to install. One that needs a library it does not name passes on the machine that built it and fails there. Ubuntu: a
  container of the bare image of the same release; macOS: the same machine, with Homebrew, `/opt`, `/usr/local` and the
  project out of the program's reach; Windows: a container of the bare Windows Server Core (on GitHub in
  the variants on `windows-2022` only, when there are any: it is there already). Locally it needs Docker on
  Ubuntu and Windows; without it, a warning. `smoke(..., clean=False)`: only the machine that built it.
- **Changed: the smoke test of a deployment for Linux needs csCMake 2.0**, whose deployments have a `README.md` and an
  `install-system-packages.sh` instead of `system-requirements.txt`. A project with one moves to csCMake 2.0 together with
  csorchestrator 1.1, then `csorchestrator generate github`.
- **Consumers: a library tried as its users do.** `p.consumer("csLieSample", folder=lie.folder("sample"),
  checkouts=[cs_cmake])` builds a sample alone, on a clean machine with the build tools and what the packages declare, then
  starts its deployment on another clean machine. A library of the system a package needs and its recipe does not name fails
  there, not at the first user. Nothing of it is released, and a provider only consumers use is not in the manifest. The
  [user guide](docs/user-guide.md#try-a-library-as-its-users-do) has an example.
- **Changed: the names of deployments are unique in a repository**, not in the whole project. One of the project's own
  repository keeps its name; one of another repository is now `<repository>-<name>` in the steps and the manifest.
- The message of a smoke test that fails for a missing library names it.
- A build by the recipe's own commands (`Commands`) that runs csCMake can have a `deployment(...)` too.
- The folders in the commands of `Commands` have `/` on the Windows runners too, as in a local build.

## v1.0.0 (2026-12-16)

A new csorchestrator, written from scratch: a recipe says what a project builds and releases, not how. The
[user guide](docs/user-guide.md) explains all of it.

**Breaking: nothing of 0.1.x is read.** A project moves by writing its recipe anew (`create_recipe()` on
`csorchestrator.api`) and takes only providers released with 1.0. It needs csCMake 1.4.0, for its `src` layouts.

- **The recipe.** Repositories, dependencies, packages, providers and deployments on one object, `Project`; the order of the
  builds follows from the dependencies. The names of `csorchestrator.api` stay as they are in every 1.x.
- **One workspace**, `_csw`: checkouts, builds, the packages of the providers, the release. `cs-workspace.local.toml` holds
  a developer's own choices (a branch, a checkout left alone, a provider's release on this machine, profiles).
- **Run what is needed**: profiles (`all`, `build`, `quality`, ...), variants and compilers. A run stops cleanly, with its
  whole process tree, and leaves nothing half-made; local work in a checkout is never lost without asking.
- **Three ways to use it**: the command line (`run`, `describe`, `status`, `generate`, `clean`, `workspace`, `runs`), a terminal
  UI (`tui`) and a window (`gui`), with the same choices.
- **Workflows that stand alone**: `generate github` translates the whole recipe; a runner never reads it. The workflow
  installs the csorchestrator that wrote it, and a second one runs again the jobs GitHub had no machine for. The summary of
  the run has a table of what was made.
- **Releases in two tags**: `vX.Y.Z-rcN` builds and publishes a candidate, `vX.Y.Z` publishes the same files as the final,
  without building. A release lists its packages with their checksums in `<name>-<version>.csOrchestratorManifest`.
- **Providers**: their packages are downloaded and checked, with those they depend on; where a variant is missing, the most
  compatible one is taken, and said. What a package needs of Ubuntu comes with it.
- **Packages of the system**: installed on GitHub; on a developer's machine only looked for, before anything is built, with
  the command that installs them.
- **Quality checks** (clang-tidy, coverage, sanitizers) and **smoke tests** of the deployments, also with a display and
  OpenGL, the same locally and on GitHub.
- **Builds not made by csCMake** (`Commands`), and software of the system installed by the project's own scripts.
- **The `orin` variants**: NVIDIA Jetson Orin.
- **Documentation**: <https://cscosine.github.io/csorchestrator/>, and the Claude Code plugin `csorchestrator` for the
  projects.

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
