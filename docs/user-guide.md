# User guide

How to build, change and release a project with csorchestrator. A project is a repository with a recipe, the script
`<name>_project.py`: it says which repositories are checked out and built, for which platforms, and what is released. The
same recipe runs on your machine and as a GitHub workflow, which csorchestrator writes.

- [The words](#the-words)
- [Set up and build](#set-up-and-build)
- [Choose what runs](#choose-what-runs)
- [Work on a library](#work-on-a-library)
- [Write a recipe](#write-a-recipe)
- [Try a library as its users do](#try-a-library-as-its-users-do)
- [The workflow on GitHub](#the-workflow-on-github)
- [Make a release](#make-a-release)
- [When something fails](#when-something-fails)

## The words

| Word | Meaning |
|---|---|
| Recipe | `<name>_project.py`, with a function `create_recipe()` |
| Step | One thing a run does: a checkout, the build of a library, a package. `csorchestrator describe` lists them |
| Variant | A platform to build for: system, architecture, compiler, generator. Its name is csCMake's, e.g. `csv1-linux-ubuntu24.04-x64-generic-gcc-default-ninjamulticonfig` |
| Profile | A choice of steps with a name: `all`, `build`, ... |
| Provider | Another project, whose released packages are downloaded instead of built |
| Workspace | The folder `_csw` of the project, where everything is written. Git ignores it |

## Set up and build

```bash
./setup.sh                      # Windows: .\setup.ps1
source .venv/bin/activate       # Windows: .\.venv\Scripts\Activate.ps1
csorchestrator describe         # its steps, profiles and the variants of this machine
csorchestrator run              # everything, in those variants
csorchestrator gui              # the same in a window; tui: in the terminal
```

Run these in the folder of the project: the recipe is found there. From another folder: `--recipe <file>`.

csorchestrator never installs anything on your machine. When a package of the system is missing, it says so before
anything is built, with the command that installs it.

In the workspace:

| Folder | Holds |
|---|---|
| `src/<name>` | The checkouts |
| `build/<variant>/<name>`, `install/<variant>/<name>` | The builds, and what they install |
| `libs/<variant>/<package>` | The packages of the providers |
| `release/` | The packages made here, and the release |

`csorchestrator clean build` deletes one area, `clean all` the whole workspace; the plan is shown first, and a checkout
with local work is kept. `csorchestrator workspace --to <folder>` puts the workspace on another disk. `csorchestrator runs
show --log` shows the output of the last run.

## Choose what runs

`csorchestrator run -p <profile>`:

| Profile | Runs |
|---|---|
| `all` (the default) | Checkouts, providers, builds with their tests, packages. Not the quality checks nor the smoke tests |
| `checkout` | The checkouts |
| `checkout-build` | Checkouts, providers, builds |
| `build` | Providers and builds, of the sources as they are |
| `release` | The packages and the release, from what is installed |
| `quality` | clang-tidy, coverage, sanitizers, of what is built |
| `smoke` | The deployments, each started here and on a clean machine; the samples of the libraries, built on a clean machine |

Fewer variants: `--compiler gcc`, or `--variant <name>`; both can be repeated. `csorchestrator describe -p <profile>` says
what would run, and why the rest would not.

Your own choices go in `cs-workspace.local.toml`, beside the recipe, which Git ignores. The GUI and the TUI can write the
profiles for you.

```toml
[repos.csCore]
mode = "keep"                       # leave this checkout as it is

[repos.csLie]
ref = "feature/lie-update"          # another branch, tag or commit

[providers.csfoundation]            # a release on this machine, instead of GitHub's
folder = "../csfoundation/_csw/release/csfoundation-0.5.0"

[profiles.core]
description = "csCore with gcc, debug"
select = [
  { tag = "provide" },
  { step = "build/csCore", compilers = ["gcc"], configurations = ["debug"] },
]
```

The mode of a checkout says what a run does with it:

| Mode | A run |
|---|---|
| `update` (the default) | Fetches, and moves the checkout forward to the recipe's ref. With local changes it stops: nothing is lost |
| `keep` | Leaves it as it is, without the network |
| `reset` | Puts it at the recipe's ref and drops the local work, after asking |

For one run: `--mode keep`. `csorchestrator status` shows every checkout: branch, commit, changes.

## Work on a library

Most libraries have no recipe of their own: a project builds them. Three ways to work on one, with csVisOpenGL as the
example. csfoundation builds it, on csCore (built by csfoundation too), Qt and the base libraries (providers).

### In the project that builds it: the one to start with

Best when the change may touch the libraries below it too. In csfoundation's `cs-workspace.local.toml`:

```toml
[repos.csVisOpenGL]
mode = "keep"

[profiles.vis]
description = "csVisOpenGL and what it needs"
select = [{ tag = "checkout" }, { tag = "provide" }, { step = "build/csCore" }, { step = "build/csVisOpenGL" }]
```

```bash
csorchestrator run -p vis --compiler gcc
```

Then work in `_csw/src/csVisOpenGL`, a normal Git clone: edit, build, commit and push from there. `keep` makes sure that
no run touches it.

### With a small recipe of your own

Best for long work on that library only: csCore is downloaded, not built. In an empty folder outside the library:

```python
"""my-vis_project.py"""

from csorchestrator.api import DEBUG, RELEASE, CsCMake, Project, Recipe, Use, cscmake


def create_recipe() -> Recipe:
    p = Project("my-vis", variants=cscmake.default_variants(), git="https://github.com/cscosine")
    p.repo("csCMake", ref="v2.0.0")
    libs = p.provider("third_party_base_libs", version="0.2.0")
    foundation = p.provider("csfoundation", version="0.5.0")
    qt = p.provider("csqt6", version="6.12.0-cs.1")
    vis = p.repo("csVisOpenGL", ref="main").build(CsCMake(DEBUG, RELEASE))
    vis.depends_on(foundation["csCore"], libs["eigen3"], qt["qt6"]).depends_on(libs["Catch2"], use=Use.TEST)
    return p.recipe()
```

It is temporary: the csCore it uses is the one of a release, which ages. The project that builds the library is still what
tests the change.

### Without csorchestrator

The library is plain CMake: its dependencies are found with `find_package`. Build or install them as you prefer, and name
their folders in `CMAKE_PREFIX_PATH`. csCMake is needed too, where the library's presets look for it.

## Write a recipe

```python
import tomllib
from pathlib import Path

from csorchestrator.api import DEBUG, RELEASE, Check, CsCMake, Project, Recipe, Triggers, Use, cscmake, smoke

VERSION = tomllib.loads((Path(__file__).parent / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def create_recipe() -> Recipe:
    p = Project(
        "myapp", variants=cscmake.default_variants(), git="https://github.com/cscosine", depth=1, version=VERSION
    )
    p.repo("csCMake", ref="v2.0.0")                             # needed by every csCMake build

    libs = p.provider("third_party_base_libs", version="0.2.0")  # downloaded, not built
    qt = p.provider("csqt6", version="6.12.0-cs.1")

    core = p.repo("myCore", ref="main").build(CsCMake(DEBUG, RELEASE, checks=(Check.TIDY,)))
    core.depends_on(libs["eigen3", "fmt"]).depends_on(libs["Catch2"], use=Use.TEST)
    core.publish()                                              # a package of the release

    app = p.self_repo().build(CsCMake(DEBUG, RELEASE))          # the sources beside the recipe
    app.depends_on(core, qt["qt6"])
    app.deployment("app").smoke("bin/myapp", "--smoke", requires=smoke.qt_gui())

    return p.recipe(triggers=Triggers(branches=("main",), schedule="40 4 * * 1"))
```

- **Import from `csorchestrator.api` only.** Its names stay as they are in every 1.x; the other modules may change.
- **`depends_on`**: the order of the builds follows from it. What the thing is needed for is `use=`:

  | `use=` | For | The consumers of the package need it too |
  |---|---|---|
  | `Use.BUILD` (the default) | What it is built against | Yes |
  | `Use.BUILD_ONLY` | A tool, or a library inside it | No |
  | `Use.TEST` | Its tests | No |
  | `Use.SOURCE` | A repository whose sources it reads | No |

- **`publish()`**: a package for every variant; `publish(Package.HEADERS)` for a header-only library, one per system.
- **`deployment("app")`**: an application ready to run, as csCMake's `cs_deployment` makes it; `smoke(...)` starts it
  from its archive, on the machine that built it. Since 1.1 it then starts it on a clean machine too, with only what the
  deployment's `install-system-packages.sh` installs: a library it needs and does not name fails there. It is a container of
  the bare system on Ubuntu and Windows (locally: with Docker, on Windows set to Windows containers, else a warning); on
  macOS the same machine, with Homebrew, `/opt`, `/usr/local` and the project out of reach. On GitHub, of
  the Windows variants only those on `windows-2022` have it, when there are any: the other image downloads the container
  each time, about 5 minutes, to find the same. `smoke(..., clean=False)` skips it. Needs csCMake 2.0.
- **`system(apt=[...])`**: packages of Ubuntu a build needs; `when=On(compiler=Compiler.CLANG)` for some builds only.
  They are installed on GitHub and looked for on your machine. With `Use.BUILD` the consumers of the package get them too,
  so they do not repeat them.
- **`checks=`**: the quality checks, in one job on GitHub and here with `run -p quality`. `Check.TIDY` needs the version of
  clang-tidy pinned in the project's `pyproject.toml`, in its development dependencies: `clang-tidy==<version>`.
- **The build is not csCMake's**: `Commands`, with the commands of the recipe (csqt6 does it for Qt).
- **A provider has no package for a variant**: the most compatible one is taken, e.g. gcc's for clang. `describe` says
  which.

After a change, `csorchestrator describe` checks the recipe without building anything.

## Try a library as its users do

Since 1.1. The tests of a library run where it was built, with everything that machine has. A **consumer** is a small
program, with a `CMakeLists.txt` of its own, built as the user of the released packages builds it: alone, on a clean
machine with the build tools and what the packages declare. Its deployment is then started on another clean machine.
A package of the system the library needs and its recipe does not name fails the first, one the program needs to run fails
the second.

```python
from csorchestrator.api import DEBUG, RELEASE, CsCMake, Project, Recipe, cscmake


def create_recipe() -> Recipe:
    p = Project("mylibs", variants=cscmake.default_variants(), git="https://github.com/cscosine", version="1.0.0")
    cs_cmake = p.repo("csCMake", ref="v2.0.0")
    libs = p.provider("third_party_base_libs", version="0.2.0")
    core = p.repo("myCore", ref="main").build(CsCMake(DEBUG, RELEASE)).depends_on(libs["eigen3"]).publish()

    sample = p.consumer("myCoreSample", folder=core.folder("sample"), checkouts=[cs_cmake])
    sample.build(CsCMake(RELEASE)).depends_on(core)
    sample.deployment("sample").smoke("bin/myCoreSample")
    return p.recipe()
```

- **`folder=`**: where its sources are: `core.folder("sample")` in a repository of the recipe, `p.folder("samples/fmt")` in
  the project itself.
- **`checkouts=`**: the sources it needs beside its own, csCMake first of all. Nothing else is there.
- **`depends_on`**: the packages it uses, of this project (published ones) and of its providers. Those they depend on come
  with them. A provider that only consumers use does not become one of the release.
- **`system(apt=[...])`**: only what its own sources need. What a package needs is declared where the package is made.
- **Its `CMakePresets.json`** includes csCMake's presets of the layout `standalone`, as a project cloned alone has them.
- **Its deployment** is not released.

It is built in every variant: on GitHub, and here with `csorchestrator run -p smoke`, after a `run`. The clean machine is a
container of the bare system on Ubuntu, which needs Docker here: without it the sample is built as the machine is, with a
warning. On macOS it is the same machine with Homebrew, `/opt`, `/usr/local` and the project out of reach. On Windows the
sample is built on the runner with the environment reduced to the build tools, and started in a container.

## The workflow on GitHub

```bash
csorchestrator generate github
```

It writes `.github/workflows/<name>.yml`, a job for each variant, and `<name>-retry.yml`, which runs again the jobs GitHub
had no machine for (it works from the default branch only). Never edit them: change the recipe, generate, commit both.
With `--check` the command exits with 3 when a file was out of date, for a pre-commit hook.

The workflow runs on demand, always; on a push and on a schedule as `Triggers` says; and on the tag of a version. It
installs the release of csorchestrator that generated it, so the same commit is built in the same way next year. To move a
project to another csorchestrator: `copier update -d csorchestrator_version=<tag>`, `./setup.sh`, then `generate github`.
While csorchestrator itself is being changed: `p.recipe(csorchestrator=FromGit("<branch>"))`.

## Make a release

The version is in the recipe, the final one: `1.2.0`, never `1.2.0-rc1`. A release takes two tags on the same commit:

1. **`v1.2.0-rc1` builds.** Every variant is built, tested and packaged, then published as a pre-release. Try it: another
   project can name it already, `p.provider("myapp", version="1.2.0-rc1")`. If something is wrong, fix it and tag
   `v1.2.0-rc2`.
2. **`v1.2.0` builds nothing.** It takes the last candidate published on that commit and publishes the same files as the
   final release, in a few minutes. What you tried is what is released.

```bash
git tag v1.2.0-rc1 && git push origin v1.2.0-rc1
# the pre-release is there, and good:
git tag v1.2.0 'v1.2.0-rc1^{commit}' && git push origin v1.2.0
```

The tag of a final fails, and says what to do, when that commit has no published candidate.

A project built against the candidate of a provider (`version="1.2.0-rc1"`) needs no change for its own final: release the
provider first, then tag the project. Its final names the provider's final, which has the same files. Only when the
provider's final came from another candidate (`rc2`) the project needs a new candidate, built against that.

The page of the release starts with a table of what to download for each system. The file
`<name>-<version>.csOrchestratorManifest` lists every package with its checksum: it is what the consumers read.

A release on your machine, to try a consumer before anything is published: `csorchestrator run` in the provider, then its
folder in the consumer's `cs-workspace.local.toml` (`[providers.<name>]`, above).

## When something fails

- **On your machine**: the end of the run says which step failed and why; `csorchestrator runs show --log` has its whole
  output. A step alone can be run again with a profile, or from the GUI.
- **On GitHub**: open the job of the variant; the step that failed has the name of the repository and of what it did. The
  summary of the run has a table of the packages made.
- **Jobs cancelled with no step**: GitHub had no machine for them. The retry workflow starts them again when the run has
  ended.
- **Wrong recipe, profile or plan** (exit code 2): nothing ran; the message says where and what to do.
- **A bug of csorchestrator** (exit code 70): the report is in `_csw/.csorchestrator/bug-reports/`.
