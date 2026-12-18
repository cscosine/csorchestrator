"""The project API: what a project's recipe, and the assessor of its smoke tests, import. The one public module of
csorchestrator::

    from csorchestrator.api import DEBUG, RELEASE, CsCMake, Package, Project, Recipe, cscmake

    def create_recipe() -> Recipe:
        p = Project("libs", variants=cscmake.default_variants(), git="https://github.com/me", version="1.2.0")
        p.repo("csCMake", ref="v2.0.0")
        eigen = p.repo("eigen3", ref="v5.0.1").build(CsCMake(RELEASE)).publish(Package.HEADERS)
        p.repo("fmt", ref="v12.2.1").build(CsCMake(DEBUG, RELEASE)).depends_on(eigen).publish()
        return p.recipe()

The names of ``__all__``, and of the ``__all__`` of its three helpers (``cscmake``: the variants; ``commands``: a build
by the recipe's own commands; ``smoke``: what a smoke test needs and expects), stay as they are in every 1.x: a release
adds to them, and changes or removes one only with a new major version.

Everything else may change in any version, wherever it is imported from: the other modules of csorchestrator, so the
steps, extensions, rules and profiles a recipe writes by hand (``Project.recipe(steps=, extensions=, rules=,
profiles=)``), made of their types; and ``csorchestrator-ci``, the command of the generated workflows, which install
the csorchestrator that reads it as they write it."""

from csorchestrator.api.project import Consumer, Folder, Project, ProjectError, Provider, Repo
from csorchestrator.api.recipe import Recipe
from csorchestrator.backends.github_retry import Every, Retry, WatchedWorkflow
from csorchestrator.backends.github_workflow import FromGit, Triggers
from csorchestrator.ci.smoke import SmokeRun
from csorchestrator.domain.command_build import BuildCommand
from csorchestrator.domain.configuration import Configuration
from csorchestrator.domain.cscmake_build import BuildOrder
from csorchestrator.domain.package import Package, Use
from csorchestrator.domain.platform import (
    Architecture,
    ArchitectureVariant,
    Compiler,
    CompilerVersion,
    Difference,
    Generator,
    Host,
    OsVersion,
    Platform,
)
from csorchestrator.domain.quality import Check
from csorchestrator.domain.scope import Variant
from csorchestrator.domain.system import On, Scripts, SystemSoftware
from csorchestrator.toolbox import commands, cscmake, smoke
from csorchestrator.toolbox.commands import Commands
from csorchestrator.toolbox.cscmake import DEBUG, PARANOID, REL_WITH_DEB_INFO, RELEASE, BuildFolders, CsCMake

__all__ = [
    "DEBUG",
    "PARANOID",
    "RELEASE",
    "REL_WITH_DEB_INFO",
    "Architecture",
    "ArchitectureVariant",
    "BuildCommand",
    "BuildFolders",
    "BuildOrder",
    "Check",
    "Commands",
    "Compiler",
    "CompilerVersion",
    "Configuration",
    "Consumer",
    "CsCMake",
    "Difference",
    "Every",
    "Folder",
    "FromGit",
    "Generator",
    "Host",
    "On",
    "OsVersion",
    "Package",
    "Platform",
    "Project",
    "ProjectError",
    "Provider",
    "Recipe",
    "Repo",
    "Retry",
    "Scripts",
    "SmokeRun",
    "SystemSoftware",
    "Triggers",
    "Use",
    "Variant",
    "WatchedWorkflow",
    "commands",
    "cscmake",
    "smoke",
]
