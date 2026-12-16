# csorchestrator

One Python script per project: it runs on your machine or as a generated GitHub workflow, and releases binary packages.

A project is a repository with a recipe, the script `<name>_project.py`: it says which repositories are checked out and
built, for which platforms, and what is released. In its folder:

```bash
csorchestrator describe         # its steps, profiles and the variants of this machine
csorchestrator run              # everything, in those variants
csorchestrator gui              # the same in a window; tui: in the terminal
csorchestrator generate github  # the workflow of GitHub, after a change of the recipe
```

| To | Refer to |
|---|---|
| Build a project, all or part of it | [Set up and build](user-guide.md#set-up-and-build), [Choose what runs](user-guide.md#choose-what-runs) |
| Change a library that a project builds | [Work on a library](user-guide.md#work-on-a-library) |
| Say what a project builds and releases | [Write a recipe](user-guide.md#write-a-recipe) |
| Build it on GitHub | [The workflow on GitHub](user-guide.md#the-workflow-on-github) |
| Release it | [Make a release](user-guide.md#make-a-release) |
| Find out why a run failed | [When something fails](user-guide.md#when-something-fails) |

This site describes the latest release; what changed in each one is in the
[changelog](https://github.com/cscosine/csorchestrator/blob/main/CHANGELOG.md). A recipe written for a 1.x works with every
later 1.x: what is newer than 1.0 says since which version it is there.

```{toctree}
:hidden:

user-guide
```
