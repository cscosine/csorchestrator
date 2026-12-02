"""The command line: ``csorchestrator --recipe <script> run -p <profile>``, ``describe``, ``runs``.

Two folders, as CMake's source and build folders: the **project folder** (the script's: the sources, and the
developer's ``cs-workspace.local.toml``) and the **workspace** (everything written: the steps' work and
``.csorchestrator/``), by default ``<project>/_csw``; a workspace that is or contains the project folder is refused,
so the sources are never written to.

A project script can also call ``main(recipe=create_recipe())`` itself. Every command is guarded (B19): an
unexpected exception is a bug report and the exit code ``INTERNAL``, never a traceback.
"""

import argparse
import sys
import traceback
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import TextIO, assert_never

from csorchestrator.api.recipe import Recipe
from csorchestrator.application.recipe_file import load_recipe
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.effects import Effect
from csorchestrator.domain.events import Status
from csorchestrator.domain.plan import Plan, Reused, Selected, Skipped, make_plan
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.result import Result
from csorchestrator.engine.bus import EventBus
from csorchestrator.engine.console import ConsoleSink, diagnostic_lines
from csorchestrator.engine.executor import Executor
from csorchestrator.engine.guard import internal_error, write_bug_report
from csorchestrator.engine.history import KEEP, RecordedDiagnostic, RecordedRun, RecordedStep, RunHistory, StepOutcome
from csorchestrator.engine.profiles import Available, available_profiles, find_profile
from csorchestrator.engine.run_record import RunRecordSink

Confirm = Callable[[str], bool]
WORKSPACE = "_csw"  # the default workspace in the project folder: csCMake's standalone layout (plan B14)


class ExitCode(IntEnum):
    OK = 0
    FAILED = 1  # the run failed
    INVALID = 2  # nothing ran: the command line, the recipe, the profile or the plan is wrong
    INTERNAL = 70  # a csorchestrator bug: see the bug report
    INTERRUPTED = 130  # stopped on request (Ctrl-C)


@dataclass(frozen=True, kw_only=True)
class _Session:
    recipe: Recipe
    workspace: Path
    available: tuple[Available, ...]
    out: TextIO
    err: TextIO

    def report(self, diagnostics: Sequence[Diagnostic]) -> None:
        if diagnostics:
            print("\n".join(diagnostic_lines(tuple(diagnostics))), file=self.err, flush=True)

    def plan(self, profile_name: str) -> Result[Plan]:
        profile = find_profile(self.available, profile_name)
        if profile.value is None:
            return Result.failure(profile.diagnostics)
        return make_plan(self.recipe.steps, profile.value, self.recipe.rules)


def _ask(question: str) -> bool:
    if not sys.stdin.isatty():
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _run(session: _Session, args: argparse.Namespace, confirm: Confirm) -> ExitCode:
    planned = session.plan(args.profile)
    session.report(planned.diagnostics)
    plan = planned.value
    if plan is None:
        return ExitCode.INVALID
    if Effect.DESTRUCTIVE in plan.effects and not args.yes:
        destructive = [f"{e.step.key.describe()} ({a.name})" for e in plan.selected for a in e.actions if a.destructive]
        if not confirm("destructive: " + ", ".join(destructive) + ". Go on?"):
            print("nothing done: destructive actions not confirmed (--yes to confirm)", file=session.err)
            return ExitCode.INVALID
    RunHistory(session.workspace).prune(keep=KEEP - 1)  # with this run: KEEP
    bus = EventBus()
    bus.subscribe(ConsoleSink(session.out, session.err))
    bus.subscribe(RunRecordSink(session.workspace))
    running = Executor(plan=plan, backend=session.recipe.backend, bus=bus, workspace=session.workspace).start()
    try:
        while not running.wait(0.2):
            pass
    except KeyboardInterrupt:
        print("stopping: the running command and its processes are killed, the rest skipped", file=session.err)
        running.stop()
    outcome = running.join()
    return {Status.SUCCESS: ExitCode.OK, Status.FAILED: ExitCode.FAILED, Status.INTERRUPTED: ExitCode.INTERRUPTED}[
        outcome.status
    ]


_MARKS = {Selected: "+", Skipped: "-", Reused: "="}


def _describe(session: _Session, args: argparse.Namespace) -> ExitCode:
    planned = session.plan(args.profile) if args.profile else None
    if planned is not None:
        session.report(planned.diagnostics)
        if planned.value is None:
            return ExitCode.INVALID
    plan = planned.value if planned is not None else None
    recipe = session.recipe
    lines = [f"recipe {recipe.name}: {len(recipe.steps)} step(s), workspace {session.workspace}"]
    if plan is None:
        lines.append("what a profile does with each step: describe -p <profile>")
    else:
        origin = next(a.origin for a in session.available if a.profile is plan.profile)
        lines.append(
            f"profile {plan.profile.name} ({origin.value}): runs {len(plan.selected)} of {len(recipe.steps)} step(s)"
        )
    lines.append("")
    for step in recipe.steps:
        entry = plan.entry(step.key) if plan is not None else None
        mark = _MARKS[type(entry.decision)] if entry is not None else " "
        lines.append(f"{mark} {step.key.describe():<24} {step.title}".rstrip())
        extras = [a.name + (" (destructive)" if a.destructive else "") for a in step.extras]
        details = [
            *([entry.decision.describe()] if entry is not None else []),
            "actions: " + ", ".join([f"{step.default.name} (default)", *extras]),
            *(["tags: " + ", ".join(sorted(step.tags))] if step.tags else []),
            *(["needs: " + ", ".join(step.needs)] if step.needs else []),
            *(f"writes {c.resource.describe()}: {c.content}" for c in step.claims()),
        ]
        lines += [f"      {d}" for d in details]
    lines += ["", "profiles (-p):"]
    lines += [f"  {a.profile.name} ({a.origin.value}): {a.profile.description}" for a in session.available]
    lines += [
        "",
        "step [x]: the step in variant x.  + runs  - skipped  = done by another step (with -p).",
        "a profile selects steps (by id, by tag, or all), each with its default action or the ones named,",
        "in every variant or the ones named (common steps are in every variant).",
    ]
    print("\n".join(lines), file=session.out, flush=True)
    return ExitCode.OK


def _duration(seconds: float | None) -> str:
    return f"{seconds:.1f}s" if seconds is not None else "-"


def _recorded_lines(diagnostics: tuple[RecordedDiagnostic, ...], indent: str) -> list[str]:
    lines = []
    for d in diagnostics:
        lines.append(f"{indent}{d.level.value}: {d.message} [{d.code}]")
        if d.hint:
            lines.append(f"{indent}  hint: {d.hint}")
    return lines


def _step_line(step: RecordedStep) -> str:
    number = f"{step.number}.{step.action_number}" if step.action_number is not None else f"{step.number}"
    label = f"{step.label} ({step.action})" if step.action is not None else step.label
    match step.outcome:
        case StepOutcome.SKIPPED:
            detail = step.reason or ""
        case StepOutcome.REUSED:
            detail = f"done by {step.by}"
        case StepOutcome.SUCCESS | StepOutcome.FAILED | StepOutcome.INTERRUPTED:
            detail = _duration(step.duration_s)
        case _:  # pragma: no cover - mypy proves every outcome is matched
            assert_never(step.outcome)
    return f"  {number:>5} {label:<32} {step.outcome.value:<11} {detail}"


def _show(run: RecordedRun, with_log: bool) -> list[str]:
    lines = [
        f"run {run.run_id}: profile {run.profile}, started {run.started}, {run.state.value},"
        f" {_duration(run.duration_s)}",
        f"  folder {run.folder}",
    ]
    for step in run.steps:
        lines.append(_step_line(step))
        lines += _recorded_lines(step.diagnostics, "        ")
        if step.log is None:
            continue
        if not with_log:
            lines.append(f"        log {step.log}")
        elif step.log.is_file():
            lines += [f"        | {line}" for line in step.log.read_text(encoding="utf-8").splitlines()]
        else:
            lines.append(f"        log {step.log}: missing")
    if run.notices:
        lines += ["  notices:", *_recorded_lines(run.notices, "    ")]
    lines += _recorded_lines(run.diagnostics, "  ")
    return lines


def _runs(workspace: Path, args: argparse.Namespace, out: TextIO, err: TextIO, confirm: Confirm) -> ExitCode:
    """The history of the runs (B17): list, show one (the last by default), clean."""
    history = RunHistory(workspace)
    match args.runs_command:
        case "show":
            found = history.find(args.id)
            if found.value is None:
                print("\n".join(diagnostic_lines(found.diagnostics)), file=err)
                return ExitCode.INVALID
            print("\n".join(_show(found.value, args.log)), file=out, flush=True)
        case "clean":
            if not args.yes and not confirm(f"delete every run in {history.root}?"):
                print("nothing deleted (--yes to confirm)", file=err)
                return ExitCode.INVALID
            print(f"{history.clean()} run(s) deleted", file=out)
        case _:
            listed = history.runs()
            if listed.diagnostics:
                print("\n".join(diagnostic_lines(listed.diagnostics)), file=err)
            runs = listed.value or ()
            lines = [f"{r.run_id}  {r.profile:<16} {r.state.value:<11} {_duration(r.duration_s)}" for r in runs]
            lines.append(f"{len(runs)} run(s) in {history.root}; runs show [ID] [--log]")
            print("\n".join(lines), file=out, flush=True)
    return ExitCode.OK


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="csorchestrator", description="Run a project's recipe, or describe it.")
    parser.add_argument("--recipe", type=Path, help="the project script (with create_recipe())")
    parser.add_argument(
        "--workspace", type=Path, help=f"where everything is written (default: {WORKSPACE} next to the project script)"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run the steps a profile selects")
    run.add_argument("-p", "--profile", default=ALL.name, help=f"the profile (default: {ALL.name})")
    run.add_argument("--yes", action="store_true", help="confirm destructive actions without asking")
    describe = commands.add_parser("describe", help="the steps, their actions, the profiles")
    describe.add_argument("-p", "--profile", help="also what this profile does with each step")
    runs = commands.add_parser("runs", help=f"the runs of the workspace (the last {KEEP} are kept)")
    runs_commands = runs.add_subparsers(dest="runs_command")
    show = runs_commands.add_parser("show", help="what a run did (the last one by default)")
    show.add_argument("id", nargs="?", help="the run id, or a unique start of it")
    show.add_argument("--log", action="store_true", help="also the output of each step")
    clean = runs_commands.add_parser("clean", help="delete every run")
    clean.add_argument("--yes", action="store_true", help="without asking")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    recipe: Recipe | None = None,
    script: Path | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
    confirm: Confirm = _ask,
) -> int:
    """``recipe`` given: the project script calls this itself (``script``: its path, for the project folder)."""
    out, err = out or sys.stdout, err or sys.stderr
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:  # argparse: --help, or a usage error it has already printed
        return ExitCode.OK if e.code == 0 else ExitCode.INVALID
    script = args.recipe or script
    # absolute: commands run inside the workspace, a relative path would be read from there a second time
    project = (script.parent if script is not None else Path.cwd()).resolve()
    workspace: Path = (args.workspace or project / WORKSPACE).resolve()
    if workspace == project or workspace in project.parents:
        print(
            f"error: the workspace {workspace} is or contains the project folder {project}: it would write into the"
            f" sources\n  hint: leave --workspace out ({WORKSPACE} in the project folder) or give a folder outside",
            file=err,
        )
        return ExitCode.INVALID
    try:
        if args.command == "runs":  # reads the workspace only: the recipe is not loaded
            return _runs(workspace, args, out, err, confirm)
        if recipe is None:
            if script is None:
                print("error: no project script: --recipe <file>", file=err)
                return ExitCode.INVALID
            loaded = load_recipe(script)
            if loaded.value is None:
                print("\n".join(diagnostic_lines(loaded.diagnostics)), file=err)
                return ExitCode.INVALID
            recipe = loaded.value
        if not workspace.is_dir():
            workspace.mkdir(parents=True)
            print(f"workspace {workspace} created", file=err)
        available = available_profiles(recipe.profiles, project)
        if available.value is None:
            print("\n".join(diagnostic_lines(available.diagnostics)), file=err)
            return ExitCode.INVALID
        session = _Session(recipe=recipe, workspace=workspace, available=available.value, out=out, err=err)
        if args.command == "run":
            return _run(session, args, confirm)
        return _describe(session, args)
    except Exception as e:  # the guard of a command (B19)
        where = f"the command {args.command!r}"
        report = write_bug_report(workspace, where, e, traceback.format_exc(), ())
        print("\n".join(diagnostic_lines((internal_error(where, e, report),))), file=err)
        return ExitCode.INTERNAL


def entry() -> None:
    """The ``csorchestrator`` console script."""
    sys.exit(main())
