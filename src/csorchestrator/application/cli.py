"""The command line: ``csorchestrator [--recipe <script>] run [-p <profile>] [--mode update|keep|reset]``,
``describe``, ``status``, ``clean src|build|install|deploy|all``, ``runs``, ``workspace [--to <folder> | --home]``,
``tui``, ``gui``. Without ``--recipe``, the project script of the current folder, when it has exactly one
(``opening.find_script``).

Two folders, as CMake's source and build folders: the **project folder** (the script's: the sources, and the
developer's ``cs-workspace.local.toml``) and the **workspace** (everything written: the steps' work and
``.csorchestrator/``), by default ``<project>/_csw``; a workspace that is or contains the project folder is refused,
so the sources are never written to. The developer's file may place it on another disk: ``workspace = "<folder>"``
makes ``<project>/_csw`` a link to it (``engine.workspace_link``); ``workspace --to`` moves it there, empty (what
it held deleted, as ``clean all --history``), and says so in that file (``engine.move_workspace``).

A project script can also call ``main(recipe=create_recipe())`` itself. Every command is guarded (B19): an
unexpected exception is a bug report and the exit code ``INTERNAL``, never a traceback.
"""

import argparse
import importlib
import os
import sys
import traceback
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import TextIO, assert_never

from csorchestrator.api.recipe import Recipe
from csorchestrator.application.builds import build_states
from csorchestrator.application.checkouts import checkout_states, checkout_view, describe_state
from csorchestrator.application.generate import (
    Target,
    generate_github,
    generate_retry,
    is_generated,
    retry_path,
    workflow_path,
)
from csorchestrator.application.graph import dependency_graph, layer_lines, mermaid
from csorchestrator.application.opening import (
    SCRIPTS,
    WORKSPACE,
    find_script,
    has_script,
    open_project,
    place_workspace,
    project_folder,
    remember_opened,
)
from csorchestrator.application.presentation import variants_here_lines
from csorchestrator.application.report import markdown
from csorchestrator.application.session import MODE_OPTION, Session, destructive_actions
from csorchestrator.domain.checkout import Checkout, CheckoutMode
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.events import Status
from csorchestrator.domain.plan import Plan, Reused, Selected, Skipped, run_order
from csorchestrator.domain.platform import Compiler
from csorchestrator.domain.profile import ALL
from csorchestrator.domain.result import Result
from csorchestrator.domain.step import Action
from csorchestrator.engine.clean import Area, apply_clean, plan_clean
from csorchestrator.engine.console import ConsoleSink, diagnostic_lines, on_configurations
from csorchestrator.engine.guard import internal_error, write_bug_report
from csorchestrator.engine.history import KEEP, RecordedDiagnostic, RecordedRun, RecordedStep, RunHistory
from csorchestrator.engine.move_workspace import apply_move, place_of, plan_move
from csorchestrator.engine.run_record import StepOutcome
from csorchestrator.foundation.files import write_text_atomic
from csorchestrator.foundation.version import csorchestrator_version
from csorchestrator.toolbox import host_probe

Confirm = Callable[[str], bool]


class ExitCode(IntEnum):
    OK = 0
    FAILED = 1  # the run failed
    INVALID = 2  # nothing ran: the command line, the recipe, the profile or the plan is wrong
    CHANGED = 3  # generate --check: the file was out of date (written anew)
    INTERNAL = 70  # a csorchestrator bug: see the bug report
    OUTPUT_CLOSED = 141  # the reader of the output stopped (``| head``): 128 + SIGPIPE, as the shell's tools
    INTERRUPTED = 130  # stopped on request (Ctrl-C)


@dataclass(frozen=True, kw_only=True)
class _Console:
    session: Session
    out: TextIO
    err: TextIO

    def report(self, diagnostics: Sequence[Diagnostic]) -> None:
        if diagnostics:
            print("\n".join(diagnostic_lines(tuple(diagnostics))), file=self.err, flush=True)


def _ask(question: str) -> bool:
    if not sys.stdin.isatty():
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _planned(session: Session, args: argparse.Namespace, profile: str) -> Result[Plan]:
    """The plan of ``profile`` in the variants of ``--variant`` and ``--compiler`` (none: every one that runs
    here)."""
    if not args.variant and not args.compiler:
        return session.plan(profile, _mode(args))
    chosen = session.choose_variants(args.variant, [Compiler(c) for c in args.compiler])
    if chosen.value is None:
        return Result.failure(chosen.diagnostics)
    return session.plan(profile, _mode(args), variants=chosen.value)


def _run(console: _Console, args: argparse.Namespace, confirm: Confirm) -> ExitCode:
    planned = _planned(console.session, args, args.profile)
    console.report(planned.diagnostics)
    plan = planned.value
    if plan is None:
        return ExitCode.INVALID
    destructive = destructive_actions(plan)
    if destructive and not args.yes and not confirm("destructive: " + ", ".join(destructive) + ". Go on?"):
        print("nothing done: destructive actions not confirmed (--yes to confirm)", file=console.err)
        return ExitCode.INVALID
    report: Path | None = args.markdown
    if report is not None and not _report_folder(report, console.err):  # told before the run, not after it
        return ExitCode.INVALID
    origins = console.session.origins(plan.profile, _mode(args))
    running = console.session.start(plan, [ConsoleSink(console.out, console.err)], origins=origins)
    try:
        while not running.wait(0.2):
            pass
    except KeyboardInterrupt:
        print("stopping: the running command and its processes are killed, the rest skipped", file=console.err)
        running.stop()
    outcome = running.join()
    code = {Status.SUCCESS: ExitCode.OK, Status.FAILED: ExitCode.FAILED, Status.INTERRUPTED: ExitCode.INTERRUPTED}[
        outcome.status
    ]
    if report is not None and not _write_report(console, running.run_id, report) and code is ExitCode.OK:
        return ExitCode.FAILED
    return code


def _report_folder(file: Path, err: TextIO) -> bool:
    """The folder of the report, made when missing; whether the report can go there."""
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"error: --markdown {file}: {e.strerror or e}", file=err)
        return False
    if file.is_dir():
        print(f"error: --markdown {file}: a folder, not a file", file=err)
        return False
    return True


def _write_report(console: _Console, run_id: str, file: Path) -> bool:
    found = console.session.history.find(run_id)
    console.report(found.diagnostics)
    if found.value is None:
        return False
    try:
        write_text_atomic(file, markdown(found.value))
    except OSError as e:
        print(f"error: the report {file} is not written: {e.strerror or e}", file=console.err)
        return False
    print(f"wrote {file}", file=console.out, flush=True)
    return True


_MARKS = {Selected: "+", Skipped: "-", Reused: "="}
STANDARD_OUTPUT = "-"


def _destructive(action: Action) -> str:
    return ", destructive" if action.destructive else ""


def _mode(args: argparse.Namespace) -> CheckoutMode | None:
    return CheckoutMode(args.mode) if args.mode is not None else None


def _describe(console: _Console, args: argparse.Namespace) -> ExitCode:
    session = console.session
    planned = _planned(session, args, args.profile) if args.profile else None
    if planned is not None:
        console.report(planned.diagnostics)
        if planned.value is None:
            return ExitCode.INVALID
    plan = planned.value if planned is not None else None
    chosen = session.steps(mode=_mode(args))
    console.report(chosen.diagnostics)
    if chosen.value is None:
        return ExitCode.INVALID
    if plan is not None:
        steps = tuple(e.step for e in plan.entries)
    else:
        ordered = run_order(chosen.value)
        console.report(ordered.diagnostics)
        if ordered.value is None:
            return ExitCode.INVALID
        steps = ordered.value
    if args.graph is not None:
        graph = dependency_graph(steps, dependencies_only=args.dependencies_only)
        if args.graph == "mermaid":
            print(mermaid(graph, plan), end="", file=console.out, flush=True)
        else:
            print("\n".join(layer_lines(graph)), file=console.out, flush=True)
        return ExitCode.OK
    recipe = session.recipe
    lines = [f"recipe {recipe.name}: {len(recipe.steps)} step(s), workspace {session.workspace}"]
    lines += variants_here_lines(session.verdicts())
    if plan is None:
        lines.append("what a profile does with each step: describe -p <profile>")
    else:
        origin = next(a.origin for a in session.available if a.profile is plan.profile)
        lines.append(
            f"profile {plan.profile.name} ({origin.value}): runs {len(plan.selected)} of {len(recipe.steps)} step(s)"
        )
    lines.append("")
    on_disk = {state.step.key: state for state in checkout_states(steps, session.workspace)}
    builds = {state.step.key: state for state in build_states(steps, session.workspace)}
    in_recipe = {s.key: s for s in recipe.steps if isinstance(s, Checkout)}
    origins = session.origins(plan.profile if plan is not None else None, _mode(args))
    for step in steps:
        entry = plan.entry(step.key) if plan is not None else None
        mark = _MARKS[type(entry.decision)] if entry is not None else " "
        lines.append(f"{mark} {step.key.describe():<24} {step.title}".rstrip())
        extras = [a.name + (" (destructive)" if a.destructive else "") for a in step.extras]
        details = [
            *([entry.decision.describe()] if entry is not None else []),
            "actions: " + ", ".join([f"{step.default.name} (default{_destructive(step.default)})", *extras]),
            *(["tags: " + ", ".join(sorted(step.tags))] if step.tags else []),
            *(["needs: " + ", ".join(step.needs)] if step.needs else []),
        ]
        if step.key in on_disk:  # a checkout: as the run does it, and what it finds
            details += checkout_view(on_disk[step.key], in_recipe[step.key], origins.get(step.id)).lines()
        elif step.key in builds:
            details += builds[step.key].lines()
        else:
            details += [f"writes {c.resource.describe()}: {c.content}" for c in step.claims()]
        lines += [f"      {d}" for d in details]
    lines += ["", "profiles (-p):"]
    lines += [f"  {a.profile.name} ({a.origin.value}): {a.profile.description}" for a in session.available]
    lines += [
        "",
        "step [x]: the step in variant x.  + runs  - skipped  = done by another step (with -p).",
        "a profile selects steps (by id, by tag, or all), each with its default action or the ones named,",
        "in every variant or the ones named (common steps are in every variant).",
    ]
    print("\n".join(lines), file=console.out, flush=True)
    return ExitCode.OK


def _generate(console: _Console, args: argparse.Namespace) -> ExitCode:
    """The workflow of a profile, written to the project's ``.github/workflows`` (or ``--output``), and the retry one
    beside it (not on the standard output: one file there)."""
    version = csorchestrator_version()
    generated = generate_github(console.session, args.profile, version)
    console.report(generated.diagnostics)
    if generated.value is None:
        return ExitCode.INVALID
    if args.output == STANDARD_OUTPUT:
        console.out.write(generated.value)
        return ExitCode.OK
    path = Path(args.output) if args.output else console.session.project / workflow_path(console.session)
    beside = retry_path(path)
    files = [(path, generated.value)]
    current = True
    retry = generate_retry(console.session, args.profile, version, path.name)
    if retry is None:
        if beside.is_file() and is_generated(beside.read_text(encoding="utf-8")):
            print(f"{beside}: the recipe has no retry workflow any more, delete it", file=console.err)
            current = False
    else:
        console.report(retry.diagnostics)
        if retry.value is None:
            return ExitCode.INVALID
        files.append((beside, retry.value))
    for file, text in files:
        current = _write_generated(console, file, text, check=args.check) and current
    return ExitCode.OK if current or not args.check else ExitCode.CHANGED


def _write_generated(console: _Console, path: Path, text: str, *, check: bool) -> bool:
    """Write ``text`` where it differs; whether the file was up to date."""
    before = path.read_text(encoding="utf-8") if path.is_file() else None
    if before == text:
        print(f"{path} is up to date", file=console.out)
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {path}", file=console.out)
    if check:  # a pre-commit hook: the file changed, the commit stops for it to be added
        print(f"{path} was out of date: written anew, add it", file=console.err)
    return False


def _status(console: _Console) -> ExitCode:
    """Every checkout as it is on disk: instant, no network."""
    chosen = console.session.steps()
    console.report(chosen.diagnostics)
    if chosen.value is None:
        return ExitCode.INVALID
    states = checkout_states(chosen.value, console.session.workspace)
    if not states:
        print("no checkouts in the recipe", file=console.out)
        return ExitCode.OK
    width = max(len(s.step.id) for s in states)
    for state in states:
        own = " (your own)" if state.step.local_path is not None else ""
        print(f"{state.step.id:<{width}}  {describe_state(state)}  {state.path}{own}", file=console.out)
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
    label = (
        f"{step.label} ({on_configurations(step.action, step.configurations)})"
        if step.action is not None
        else step.label
    )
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
            if args.markdown:
                print(markdown(found.value), end="", file=out, flush=True)
            else:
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
            lines.append(f"{len(runs)} run(s) in {history.root}; runs show [ID] [--log | --markdown]")
            print("\n".join(lines), file=out, flush=True)
    return ExitCode.OK


def _clean(workspace: Path, args: argparse.Namespace, out: TextIO, err: TextIO, confirm: Confirm) -> ExitCode:
    """An area of the workspace deleted (B7): the plan first, then asked (or ``--yes``); ``--dry-run``: the plan
    only."""
    planned = plan_clean(
        workspace, Area(args.area), history=args.history, discard=[Path(p) for p in args.discard or ()]
    )
    if planned.value is None:
        print("\n".join(diagnostic_lines(planned.diagnostics)), file=err)
        return ExitCode.INVALID
    plan = planned.value
    print("\n".join(plan.lines()), file=out, flush=True)
    if not plan.doomed or args.dry_run:
        return ExitCode.OK
    if not args.yes and not confirm("delete them?"):
        print("nothing deleted (--yes to confirm)", file=err)
        return ExitCode.INVALID
    done = apply_clean(plan)
    if done.diagnostics:
        print("\n".join(diagnostic_lines(done.diagnostics)), file=err)
    if done.value is None:
        return ExitCode.FAILED
    print(f"{done.value} deleted", file=out)
    return ExitCode.OK


def _workspace(project: Path, args: argparse.Namespace, out: TextIO, err: TextIO, confirm: Confirm) -> ExitCode:
    """Where the workspace is; ``--to`` / ``--home``: moved there, starting empty (what it held deleted), the plan
    first, then asked (or ``--yes``)."""
    if args.workspace is not None:
        print(f"error: --workspace given: its place is its own (move {WORKSPACE} without it)", file=err)
        return ExitCode.INVALID
    if args.to is None and not args.home:
        place = place_of(project)
        where = f"in {place.real}" if place.linked else "in the project folder"
        print(f"workspace {place.link}: {where}", file=out)
        return ExitCode.OK
    planned = plan_move(project, args.to, discard=[Path(p) for p in args.discard or ()])
    if planned.value is None:
        _tell(planned.diagnostics, err)
        return ExitCode.INVALID
    plan = planned.value
    print("\n".join(plan.lines()), file=out, flush=True)
    if plan.kept:
        print("nothing moved: the kept checkouts would stay behind (--discard PATH to delete them too)", file=err)
        return ExitCode.INVALID
    if not args.yes and not confirm("move it?"):
        print("nothing moved (--yes to confirm)", file=err)
        return ExitCode.INVALID
    moved = apply_move(plan)
    if moved.value is None:
        _tell(moved.diagnostics, err)
        return ExitCode.FAILED
    print("\n".join(diagnostic_lines(moved.diagnostics)), file=out)
    return ExitCode.OK


_SHELLS = {"tui": "run_tui", "gui": "run_gui"}


def _shell(name: str, session: Session | None, err: TextIO) -> ExitCode:
    """A UI over the view-model; its toolkit is an optional extra, imported only here."""
    try:
        module = importlib.import_module(f"csorchestrator.application.{name}")
    except ImportError as e:
        print(
            f'error: the {name} needs its extra: {e}\n  hint: pip install "csorchestrator[{name}]"',
            file=err,
        )
        return ExitCode.INVALID
    code: int = getattr(module, _SHELLS[name])(session)
    return ExitCode.OK if code == 0 else ExitCode.FAILED


def _tell(diagnostics: tuple[Diagnostic, ...], err: TextIO) -> None:
    if diagnostics:
        print("\n".join(diagnostic_lines(diagnostics)), file=err)


def _add_variants(command: argparse.ArgumentParser, note: str = "") -> None:
    """``--variant`` and ``--compiler``: each one given adds its variants."""
    command.add_argument(
        "--variant",
        action="append",
        default=[],
        metavar="NAME",
        help=f"only this variant; repeatable (default: every variant that runs on this host){note}",
    )
    command.add_argument(
        "--compiler",
        action="append",
        default=[],
        choices=[c.value for c in Compiler],
        help=f"only the variants of this compiler that run on this host; repeatable, and added to --variant{note}",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="csorchestrator", description="Run a project's recipe, or describe it.")
    parser.add_argument(
        "--recipe",
        type=Path,
        help=f"the project script, with create_recipe() (default: the {SCRIPTS} of this folder, when it has one)",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        help=f"where everything is written (default: {WORKSPACE} next to the project script, a link to the folder"
        " of `workspace` in cs-workspace.local.toml if it says one)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run the steps a profile selects")
    run.add_argument("-p", "--profile", default=ALL.name, help=f"the profile (default: {ALL.name})")
    run.add_argument("--yes", action="store_true", help="confirm destructive actions without asking")
    modes = [m.value for m in CheckoutMode]
    mode_help = "the mode of every checkout in this run (a checkout's own choice is over it)"
    run.add_argument(MODE_OPTION, choices=modes, help=mode_help)
    _add_variants(run)
    run.add_argument(
        "--markdown", type=Path, metavar="FILE", help="write the run's report here when it ends (Markdown)"
    )
    describe = commands.add_parser("describe", help="the steps, their actions, the profiles")
    describe.add_argument("-p", "--profile", help="also what this profile does with each step")
    describe.add_argument(MODE_OPTION, choices=modes, help=mode_help)
    _add_variants(describe, " (with -p)")
    describe.add_argument(
        "--graph",
        nargs="?",
        const="layers",
        choices=("layers", "mermaid"),
        help="only the graph of the repositories (a checkout and its builds; a step alone): in layers, each under "
        "the ones it depends on (default), or a Mermaid diagram (with -p: what the profile runs)",
    )
    describe.add_argument(
        "--dependencies-only",
        action="store_true",
        help="with --graph: leave out the repositories that depend on none and that none depends on",
    )
    commands.add_parser("status", help="every checkout as it is on disk (no network)")
    generate = commands.add_parser("generate", help="the CI workflow of a profile, and its retry one (offline)")
    generate.add_argument("target", choices=[t.value for t in Target], help="github: a GitHub Actions workflow")
    generate.add_argument("-p", "--profile", default=ALL.name, help=f"the profile it runs (default: {ALL.name})")
    generate.add_argument(
        "-o",
        "--output",
        help="the workflow's file, the retry one beside it as <file>-retry.yml; -: the workflow alone, on the standard"
        " output (default: .github/workflows/<recipe>.yml in the project)",
    )
    generate.add_argument(
        "--check", action="store_true", help=f"exit {ExitCode.CHANGED.value} when a file was out of date (a hook)"
    )
    clean_area = commands.add_parser("clean", help="delete an area of the workspace: the plan first, then asked")
    clean_area.add_argument(
        "area",
        choices=[a.value for a in Area],
        help="src: the checkouts; build, install, deploy: csCMake's folders; all: the workspace",
    )
    clean_area.add_argument("--history", action="store_true", help="all: the run history too")
    clean_area.add_argument(
        "--discard",
        action="append",
        metavar="PATH",
        help="a checkout kept for its local work, deleted anyway (its path in the workspace; repeat for more)",
    )
    clean_area.add_argument("--dry-run", action="store_true", help="the plan only")
    clean_area.add_argument("--yes", action="store_true", help="without asking")
    workspace = commands.add_parser(
        "workspace",
        help=f"where the workspace is; moved to another folder, or back in the project ({WORKSPACE}): it starts"
        " empty there, what it held deleted",
    )
    to = workspace.add_mutually_exclusive_group()
    to.add_argument("--to", type=Path, metavar="FOLDER", help=f"{WORKSPACE} a link to this folder (empty, or new)")
    to.add_argument("--home", action="store_true", help=f"{WORKSPACE} a folder of the project again")
    workspace.add_argument(
        "--discard",
        action="append",
        metavar="PATH",
        help="a checkout with local work, deleted anyway (its path in the workspace; repeat for more)",
    )
    workspace.add_argument("--yes", action="store_true", help="without asking")
    commands.add_parser("tui", help="the terminal UI (the [tui] extra)")
    commands.add_parser("gui", help="the desktop UI (the [gui] extra)")
    runs = commands.add_parser("runs", help=f"the runs of the workspace (the last {KEEP} are kept)")
    runs_commands = runs.add_subparsers(dest="runs_command")
    show = runs_commands.add_parser("show", help="what a run did (the last one by default)")
    show.add_argument("id", nargs="?", help="the run id, or a unique start of it")
    shown_as = show.add_mutually_exclusive_group()
    shown_as.add_argument("--log", action="store_true", help="also the output of each step")
    shown_as.add_argument(
        "--markdown", action="store_true", help="its report in Markdown: what failed first, then the steps"
    )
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
    workspace = (args.workspace or project_folder(script) / WORKSPACE).absolute()  # a bug report's, until placed
    try:
        return _command(args, script, recipe, out, err, confirm)
    except BrokenPipeError:  # not a bug: whoever read the output has stopped
        _close_output(out)
        return ExitCode.OUTPUT_CLOSED
    except Exception as e:  # the guard of a command (B19)
        where = f"the command {args.command!r}"
        report = write_bug_report(workspace, where, e, traceback.format_exc(), ())
        print("\n".join(diagnostic_lines((internal_error(where, e, report),))), file=err)
        return ExitCode.INTERNAL


def _close_output(out: TextIO) -> None:
    """The standard output on the null device: the interpreter's last flush at exit would fail again."""
    if out is not sys.stdout:
        return
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, sys.stdout.fileno())


def _command(
    args: argparse.Namespace, script: Path | None, recipe: Recipe | None, out: TextIO, err: TextIO, confirm: Confirm
) -> ExitCode:
    if args.command == "workspace":  # the project folder only
        return _workspace(project_folder(script), args, out, err, confirm)
    if args.command in ("runs", "clean"):  # the workspace only: the recipe is not loaded
        placed = place_workspace(project_folder(script), args.workspace)
        _tell(placed.diagnostics, err)
        if placed.value is None:
            return ExitCode.INVALID
        workspace = placed.value
    else:
        if script is None and recipe is None and not has_script(args.workspace):
            found = find_script(Path.cwd())
            script = found.value
            if script is None and args.workspace is None:
                if args.command in _SHELLS:
                    return _shell(args.command, None, err)  # no project: the start screen
                _tell(found.diagnostics, err)
                return ExitCode.INVALID
        host = host_probe.probe() if args.command in ("run", "describe", *_SHELLS) else None
        opened_project = open_project(script=script, workspace=args.workspace, recipe=recipe, host=host)
        _tell(opened_project.diagnostics, err)
        if opened_project.value is None:
            return ExitCode.INVALID
        workspace = opened_project.value.session.workspace
    if args.command == "runs":
        return _runs(workspace, args, out, err, confirm)
    if args.command == "clean":
        return _clean(workspace, args, out, err, confirm)
    opened = opened_project.value
    assert opened is not None  # runs and clean returned above
    if args.command in _SHELLS:
        remember_opened(opened)
        return _shell(args.command, opened.session, err)
    console = _Console(session=opened.session, out=out, err=err)
    if args.command == "run":
        return _run(console, args, confirm)
    if args.command == "status":
        return _status(console)
    if args.command == "generate":
        return _generate(console, args)
    return _describe(console, args)


def entry() -> None:
    """The ``csorchestrator`` console script."""
    sys.exit(main())
