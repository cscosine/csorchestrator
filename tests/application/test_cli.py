import io
import json
import sys
from pathlib import Path

import pytest

from csorchestrator.application import cli, session
from csorchestrator.application.cli import ExitCode, main
from csorchestrator.domain.host import HostPlatform
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.engine.executor import RunningExecution
from csorchestrator.engine.profiles import LOCAL_FILE, load_local
from csorchestrator.engine.workspace_link import is_link, remove_link
from csorchestrator.toolbox import host_probe
from tests.application.test_recipe_file import SMOKE_STEPS
from tests.smoke import smoke_recipe

SMOKE = Path(smoke_recipe.__file__)


class Cli:
    """The smoke recipe copied into a project folder of its own: the default workspace is ``<project>/_csw``."""

    def __init__(self, tmp_path: Path, *options: str) -> None:
        self.project = tmp_path / "project"
        self.project.mkdir()
        self.script = self.project / "smoke_project.py"
        self.script.write_text(SMOKE.read_text(encoding="utf-8"), encoding="utf-8")
        self.options = options
        self.workspace = self.project / "_csw"
        self.out = io.StringIO()
        self.err = io.StringIO()
        self.questions: list[str] = []
        self.answer = False

    def __call__(self, *argv: str) -> int:
        self.out, self.err = io.StringIO(), io.StringIO()
        return main(
            ["--recipe", str(self.script), *self.options, *argv],
            out=self.out,
            err=self.err,
            confirm=self._confirm,
        )

    def _confirm(self, question: str) -> bool:
        self.questions.append(question)
        return self.answer

    def local(self, text: str) -> None:
        (self.project / LOCAL_FILE).write_text(text, encoding="utf-8")


@pytest.fixture
def run(tmp_path: Path) -> Cli:
    return Cli(tmp_path)


def test_describe(run: Cli) -> None:
    assert run("describe") == ExitCode.OK
    text = run.out.getvalue()
    assert f"recipe smoke: {SMOKE_STEPS} step(s)" in text and "describe -p <profile>" in text
    assert "  shell" in text and "Write a file" in text and "      writes file smoke-output.txt: smoke" in text
    assert "      actions: run (default), clean (destructive)" in text
    assert "  build [debug]" in text and "      needs: shell" in text
    assert "  happy (the recipe): every step that succeeds" in text and "  all (csorchestrator):" in text


def test_describe_a_profile(run: Cli) -> None:
    assert run("describe", "-p", "faults") == ExitCode.OK
    text = run.out.getvalue()
    assert f"profile faults (the recipe): runs 2 of {SMOKE_STEPS} step(s)" in text
    assert "- sleep" in text and "+ fault/fail" in text and "      runs: run" in text
    run.local('[profiles.debug]\nselect = [{ tag = "happy", variants = ["debug"] }]\n')
    assert run("describe", "-p", "debug") == ExitCode.OK
    assert "+ build [debug]" in run.out.getvalue() and "- build [release]" in run.out.getvalue()
    assert "+ shell" in run.out.getvalue()  # common: in every variant
    assert run("describe", "-p", "nope") == ExitCode.INVALID
    assert "no profile 'nope'" in run.err.getvalue()
    assert run("run", "-p", "nope") == ExitCode.INVALID


def test_describe_the_graph(run: Cli) -> None:
    assert run("describe", "--graph") == ExitCode.OK
    layers = [" ".join(line.split()) for line in run.out.getvalue().splitlines()]  # the columns' widths aside
    assert layers[0] == "1 shell" and "2 build <- shell" in layers and "smokeB <- smokeA" in layers
    assert layers[-1].startswith("no dependency either way: sleep, long-output")
    assert "repo/feature-update <- cases" in layers
    assert run("describe", "--graph", "--dependencies-only") == ExitCode.OK
    assert "sleep" not in run.out.getvalue() and "build" in run.out.getvalue()
    assert run("describe", "--graph", "mermaid") == ExitCode.OK
    graph = run.out.getvalue()
    assert graph.startswith("flowchart TD\n") and '    n0["shell<br/><small>1 step</small>"]' in graph
    assert "classDef" not in graph  # no profile
    assert run("describe", "--graph", "mermaid", "-p", "faults") == ExitCode.OK
    ids = {
        line.split('["')[1].split("<br/>")[0]: line.split('["')[0].strip()
        for line in graph.splitlines()
        if '["' in line
    }
    assert f"    class {ids['shell']} skipped\n" in run.out.getvalue()
    assert f"    class {ids['fault/fail']} runs\n" in run.out.getvalue()


CYCLE = """
from csorchestrator.api.recipe import Recipe
from csorchestrator.domain.step import Step


def create_recipe() -> Recipe:
    return Recipe(name="cycle", steps=(Step(id="a", needs=("b",)), Step(id="b", needs=("a",))))
"""


def test_a_cycle_fails_before_the_run(tmp_path: Path) -> None:
    script = tmp_path / "cycle_project.py"
    script.write_text(CYCLE, encoding="utf-8")
    for command in (["describe"], ["describe", "--graph"], ["run"]):
        err = io.StringIO()
        assert main(["--recipe", str(script), *command], out=io.StringIO(), err=err) == ExitCode.INVALID
        assert "a cycle of needs: 'a' needs 'b' needs 'a' [plan.needs.cycle]" in err.getvalue(), command
    assert not (tmp_path / "_csw" / ".csorchestrator" / "runs").exists()


def test_run_the_happy_steps(run: Cli) -> None:
    assert run("run", "-p", "happy") == ExitCode.OK
    assert (run.workspace / smoke_recipe.OUTPUT).read_text() == "smoke"
    assert "< build [release] (run) success" in run.out.getvalue()
    (folder,) = (run.workspace / ".csorchestrator" / "runs").iterdir()
    assert json.loads((folder / "record.json").read_text())["state"] == "success"


def test_a_failure_and_a_bug(run: Cli) -> None:
    assert run("run", "-p", "faults") == ExitCode.FAILED
    assert "error: failed on purpose [smoke.fail]" in run.out.getvalue()
    run.local('[profiles.bug]\nselect = [{ step = "fault/raise" }]\n')
    assert run("run", "-p", "bug") == ExitCode.FAILED
    assert "RuntimeError: a bug on purpose" in run.out.getvalue()
    assert len(list((run.workspace / ".csorchestrator" / "bug-reports").iterdir())) == 1


def test_destructive_actions_are_confirmed(run: Cli) -> None:
    run.local(
        '[profiles.tidy]\nselect = [{ step = "sleep", actions = ["nap"] }, { step = "shell", actions = ["clean"] }]\n'
    )
    run.workspace.mkdir()
    (run.workspace / smoke_recipe.OUTPUT).write_text("x")
    assert run("run", "-p", "tidy") == ExitCode.INVALID
    assert run.questions == ["destructive: shell (clean). Go on?"]
    assert (run.workspace / smoke_recipe.OUTPUT).exists()
    run.answer = True
    assert run("run", "-p", "tidy") == ExitCode.OK
    assert not (run.workspace / smoke_recipe.OUTPUT).exists()
    assert run("run", "-p", "tidy", "--yes") == ExitCode.OK and len(run.questions) == 2


def test_ctrl_c_stops_the_run(run: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    original = RunningExecution.wait
    calls: list[int] = []

    def interrupted_once(self: RunningExecution, timeout: float) -> bool:  # type: ignore[type-arg]
        calls.append(1)
        if len(calls) == 1:
            raise KeyboardInterrupt
        return original(self, timeout)

    monkeypatch.setattr(RunningExecution, "wait", interrupted_once)
    assert run("run", "-p", "happy") == ExitCode.INTERRUPTED
    assert "stopping:" in run.err.getvalue() and "- shell skipped: the run was stopped" in run.out.getvalue()


def test_nothing_runs_when_the_input_is_wrong(run: Cli, tmp_path: Path) -> None:
    run.local("[other]\n")
    assert run("run") == ExitCode.INVALID and "unknown key 'other'" in run.err.getvalue()
    err = io.StringIO()
    assert main(["run"], err=err) == ExitCode.INVALID and "no project script" in err.getvalue()
    assert main(["--recipe", str(tmp_path / "none.py"), "run"], err=err) == ExitCode.INVALID
    assert "recipe.not-found" in err.getvalue()


def test_the_project_script_of_the_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without ``--recipe``: the only one of the current folder; none or several, said; a workspace made from another
    project's has its own."""
    project, other = tmp_path / "project", tmp_path / "other"
    for folder in (project, other):
        folder.mkdir()
        (folder / "smoke_project.py").write_text(SMOKE.read_text(encoding="utf-8"), encoding="utf-8")

    def cli(*argv: str) -> tuple[int, str]:
        out = io.StringIO()
        return main(argv, out=out, err=out), out.getvalue()

    monkeypatch.chdir(tmp_path)
    code, text = cli("describe")
    assert code == ExitCode.INVALID and f"no project script (*_project.py) in {tmp_path}" in text and "--recipe" in text
    assert not (tmp_path / "_csw").exists()
    monkeypatch.chdir(project)
    code, text = cli("describe")
    assert code == ExitCode.OK and f"workspace {project / '_csw'}" in text
    code, text = cli("--workspace", str(tmp_path / "ws"), "describe")  # a new workspace
    assert code == ExitCode.OK and f"workspace {tmp_path / 'ws'}" in text
    monkeypatch.chdir(other)
    code, text = cli("--workspace", str(tmp_path / "ws"), "describe")  # the first project's, not this folder's
    assert code == ExitCode.OK and not (other / "_csw").exists()
    (other / "a_project.py").write_text("", encoding="utf-8")
    code, text = cli("run")
    assert code == ExitCode.INVALID and f"several project scripts in {other}: a_project.py, smoke_project.py" in text


def test_argparse_help_and_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == ExitCode.OK
    assert main(["no-such-command"]) == ExitCode.INVALID
    assert "usage:" in capsys.readouterr().out


def test_a_project_script_calls_main_itself(tmp_path: Path) -> None:
    out = io.StringIO()
    code = main(["--workspace", str(tmp_path), "describe"], recipe=smoke_recipe.create_recipe(), out=out)
    assert code == ExitCode.OK and "recipe smoke" in out.getvalue()


def test_a_bug_in_a_command_is_a_report(run: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("cli bug")

    monkeypatch.setattr(session, "make_plan", broken)
    assert run("run") == ExitCode.INTERNAL
    assert "internal error in the command 'run': RuntimeError: cli bug" in run.err.getvalue()


def test_a_closed_output_is_no_bug(tmp_path: Path) -> None:
    class Closed(io.StringIO):
        """The output of ``| head`` once it has read enough."""

        def write(self, text: str) -> int:
            raise BrokenPipeError(32, "Broken pipe")

    err = io.StringIO()
    code = main(["--workspace", str(tmp_path), "describe"], recipe=smoke_recipe.create_recipe(), out=Closed(), err=err)
    assert code == ExitCode.OUTPUT_CLOSED and err.getvalue() == ""
    assert not (tmp_path / ".csorchestrator" / "bug-reports").exists()


def test_asking_without_a_terminal_is_a_no(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    assert not cli._ask("go?")


def test_asking_in_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("sys.stdin", Tty())
    monkeypatch.setattr("builtins.input", lambda prompt: " Yes ")
    assert cli._ask("go?")


def test_the_console_script(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["csorchestrator", "--help"])
    with pytest.raises(SystemExit) as exited:
        cli.entry()
    assert exited.value.code == ExitCode.OK


def test_the_workspace_is_created_where_asked(tmp_path: Path) -> None:
    run = Cli(tmp_path, "--workspace", str(tmp_path / "elsewhere" / "ws"))
    run.workspace = tmp_path / "elsewhere" / "ws"
    assert run("run", "-p", "happy") == ExitCode.OK
    assert "workspace" in run.err.getvalue() and "created" in run.err.getvalue()
    assert (run.workspace / smoke_recipe.OUTPUT).exists()


def test_relative_paths_are_made_absolute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "p_project.py").write_text(SMOKE.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    out = io.StringIO()
    code = main(["--recipe", "project/p_project.py", "run", "-p", "happy"], out=out, err=io.StringIO())
    assert code == ExitCode.OK, out.getvalue()
    assert (project / "_csw" / smoke_recipe.OUTPUT).read_text() == "smoke"  # the default workspace
    assert not (project / smoke_recipe.OUTPUT).exists()  # never in the sources


@pytest.mark.parametrize("where", [".", ".."])
def test_a_workspace_that_is_or_contains_the_project_is_refused(tmp_path: Path, where: str) -> None:
    run = Cli(tmp_path)
    run.options = ("--workspace", str(run.project / where))
    assert run("run", "-p", "happy") == ExitCode.INVALID
    assert "it would write into the sources" in run.err.getvalue()
    assert not (run.project / smoke_recipe.OUTPUT).exists()


def test_the_default_workspace_is_csw_in_the_project(run: Cli) -> None:
    assert run("run", "-p", "happy") == ExitCode.OK
    assert (run.project / "_csw" / smoke_recipe.OUTPUT).exists()
    assert (run.project / "_csw" / ".csorchestrator" / "runs").is_dir()
    written = sorted(p.name for p in run.project.iterdir() if p.name != "__pycache__")  # Python's, on import
    assert written == ["_csw", "smoke_project.py"]


def test_the_runs_of_the_workspace(run: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run("runs") == ExitCode.OK and "0 run(s) in" in run.out.getvalue()
    assert run("runs", "show") == ExitCode.INVALID and "no run in" in run.err.getvalue()
    assert run("run", "-p", "happy") == ExitCode.OK
    assert run("run", "-p", "faults") == ExitCode.FAILED
    assert run("runs") == ExitCode.OK
    listed = run.out.getvalue().splitlines()
    assert "faults" in listed[0] and "failed" in listed[0] and "happy" in listed[1] and "2 run(s)" in listed[2]
    last = run.out.getvalue().split()[0]
    assert run("runs", "show") == ExitCode.OK
    shown = run.out.getvalue()
    assert f"run {last}: profile faults" in shown and "error: failed on purpose [smoke.fail]" in shown
    assert run("runs", "show", last[:-2], "--log") == ExitCode.OK and run.out.getvalue() == shown
    first = listed[1].split()[0]
    assert run("runs", "show", first) == ExitCode.OK
    assert "log " in run.out.getvalue() and "| " not in run.out.getvalue()
    assert run("runs", "show", first, "--log") == ExitCode.OK and "        | " in run.out.getvalue()
    assert run("runs", "show", "nope") == ExitCode.INVALID and "matches none" in run.err.getvalue()
    assert run("runs", "clean") == ExitCode.INVALID and run.questions[-1].startswith("delete every run")
    run.answer = True
    assert run("runs", "clean") == ExitCode.OK and "2 run(s) deleted" in run.out.getvalue()


def test_the_report_of_a_run(run: Cli) -> None:
    file = run.project / "reports" / "run.md"
    assert run("run", "-p", "faults", "--markdown", str(file)) == ExitCode.FAILED
    assert f"wrote {file}" in run.out.getvalue()
    report = file.read_text(encoding="utf-8")
    assert report.startswith("# smoke: failed\n") and "### fault/fail: failed" in report
    assert "failed on purpose (`smoke.fail`)" in report
    assert run("runs", "show", "--markdown") == ExitCode.OK and run.out.getvalue() == report  # of a saved run too
    assert run("runs", "show", "--markdown", "--log") == ExitCode.INVALID


def test_a_report_that_cannot_be_written(run: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run("run", "-p", "happy", "--markdown", str(run.project)) == ExitCode.INVALID
    assert "a folder, not a file" in run.err.getvalue() and not run.workspace.joinpath(".csorchestrator/runs").exists()
    assert run("run", "-p", "happy", "--markdown", str(run.script / "run.md")) == ExitCode.INVALID  # under a file

    def full(path: Path, text: str) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cli, "write_text_atomic", full)
    assert run("run", "-p", "happy", "--markdown", str(run.project / "run.md")) == ExitCode.FAILED
    assert "is not written: No space left" in run.err.getvalue()


def test_the_runs_do_not_load_the_recipe(run: Cli) -> None:
    run.script.write_text("raise SystemExit('not loaded')", encoding="utf-8")
    assert run("runs", "clean", "--yes") == ExitCode.OK


def test_a_run_prunes_the_history(run: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session, "KEEP", 2)
    for _ in range(3):
        assert run("run", "-p", "happy") == ExitCode.OK
    assert len(list((run.workspace / ".csorchestrator" / "runs").iterdir())) == 2


def test_show_a_record_with_notices_and_a_missing_log(run: Cli) -> None:
    runs = run.workspace / ".csorchestrator" / "runs"
    diagnostic = {"level": "error", "code": "x.y", "message": "it broke", "step": None, "hint": "do this"}
    step = {"id": "a", "scope": "common", "label": "a"}
    record = {
        "run_id": "r1",
        "profile": "all",
        "started": "t",
        "state": "running",
        "steps": [{"number": 1, "step": step, "action_number": 1, "action": "run", "status": "failed",
                   "duration_s": 1.0, "diagnostics": [diagnostic], "log": "logs/1.1-a.run.log"},
                  {"number": 2, "step": {**step, "label": "b"}, "status": "reused", "by": step}],
        "notices": [diagnostic],
    }  # fmt: skip
    (runs / "r1").mkdir(parents=True)
    (runs / "r1" / "record.json").write_text(json.dumps(record), encoding="utf-8")
    (runs / "r0").mkdir()
    assert run("runs") == ExitCode.OK
    assert "r1  all" in run.out.getvalue() and "running" in run.out.getvalue()
    assert "warning: the record of run r0 cannot be read" in run.err.getvalue()
    assert run("runs", "show", "r1", "--log") == ExitCode.OK
    shown = run.out.getvalue()
    assert "b                                reused      done by a" in shown
    assert "1.1-a.run.log: missing" in shown and "  notices:\n    error: it broke [x.y]\n      hint: do this" in shown


@pytest.mark.parametrize(("command", "function"), [("tui", "run_tui"), ("gui", "run_gui")])
def test_the_shells(run: Cli, monkeypatch: pytest.MonkeyPatch, command: str, function: str) -> None:
    module = pytest.importorskip(f"csorchestrator.application.{command}", exc_type=ImportError)  # Qt may not load
    sessions: list[object] = []

    def shell(session: object) -> int:
        sessions.append(session)
        return 0

    monkeypatch.setattr(module, function, shell)
    assert run(command) == ExitCode.OK and len(sessions) == 1
    monkeypatch.setattr(module, function, lambda session: 1)
    assert run(command) == ExitCode.FAILED
    monkeypatch.chdir(run.project)  # the folder's project
    monkeypatch.setattr(module, function, shell)
    assert main([command], out=io.StringIO(), err=io.StringIO()) == ExitCode.OK and sessions[-1] is not None
    monkeypatch.setattr(module, function, lambda session: 1)
    monkeypatch.chdir(run.project.parent)  # no project script there: the start screen
    assert main([command], out=io.StringIO(), err=io.StringIO()) == ExitCode.FAILED
    monkeypatch.setattr(module, function, shell)
    assert main([command], out=io.StringIO(), err=io.StringIO()) == ExitCode.OK and sessions[-1] is None


def test_a_shell_without_its_extra(run: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "csorchestrator.application.gui", None)  # import fails: as without PySide6
    assert run("gui") == ExitCode.INVALID
    assert 'pip install "csorchestrator[gui]"' in run.err.getvalue()


def test_the_workspace_on_another_disk(run: Cli, tmp_path: Path) -> None:
    """``workspace = …`` in the developer's file: ``_csw`` a link to it, everything written there."""
    big = tmp_path / "big"
    run.local(f'workspace = "{big.as_posix()}"\n')
    assert run("run", "-p", "happy") == ExitCode.OK
    assert is_link(run.workspace) and "info: workspace" in run.err.getvalue()
    assert (big / ".csorchestrator").is_dir()  # the run record, through the link
    assert run("describe") == ExitCode.OK and "info: workspace" not in run.err.getvalue()  # already there
    assert f"workspace {run.workspace}" in run.out.getvalue()  # the logical path, not the link's target
    assert {p.name for p in big.iterdir()} > {".csorchestrator"}  # the steps' work, through the link
    assert run("clean", "all", "--yes") == ExitCode.OK
    assert is_link(run.workspace) and {p.name for p in big.iterdir()} == {".csorchestrator"}  # emptied, a link
    remove_link(run.workspace)
    (run.workspace / "build").mkdir(parents=True)
    assert run("describe") == ExitCode.INVALID and "is a folder with content" in run.err.getvalue()


def test_the_workspace_moved(run: Cli, tmp_path: Path) -> None:
    """``workspace``: where it is; ``--to`` the plan, asked, the workspace empty there, the file saying the new place;
    ``--home`` back in the project folder."""
    assert run("run", "-p", "happy") == ExitCode.OK
    assert run("workspace") == ExitCode.OK
    assert run.out.getvalue() == f"workspace {run.workspace}: in the project folder\n"
    big = tmp_path / "big"
    assert run("workspace", "--to", str(big)) == ExitCode.INVALID and "nothing moved" in run.err.getvalue()
    assert run.out.getvalue().startswith(f"move the workspace {run.workspace} to {big.resolve()}: it starts empty")
    assert run.questions == ["move it?"] and not is_link(run.workspace)
    run.answer = True
    assert run("workspace", "--to", str(big)) == ExitCode.OK and "info: workspace" in run.out.getvalue()
    assert is_link(run.workspace) and not any(big.iterdir())
    local = load_local(run.project).value
    assert local is not None and local.workspace == big.resolve()
    assert run("runs") == ExitCode.OK and "0 run(s)" in run.out.getvalue()  # started afresh
    assert run("workspace") == ExitCode.OK and f"in {big.resolve()}" in run.out.getvalue()
    assert run("workspace", "--home", "--yes") == ExitCode.OK
    assert not is_link(run.workspace) and run.workspace.is_dir()
    assert run("workspace", "--home", "--yes") == ExitCode.INVALID and "already" in run.err.getvalue()
    assert run("--workspace", str(big), "workspace") == ExitCode.INVALID and "its own" in run.err.getvalue()


VARIANTS = """
from csorchestrator.api.recipe import Recipe
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.domain.scope import PerVariant
from csorchestrator.domain.step import Step
from csorchestrator.toolbox import cscmake

U22, X64, MULTI = OsVersion.UBUNTU_22_04, Architecture.X64, Generator.NINJA_MULTI_CONFIG
VARIANTS = (
    cscmake.variant(Host.LINUX, U22, X64, Compiler.GCC, MULTI),
    cscmake.variant(Host.LINUX, U22, X64, Compiler.CLANG, MULTI),
    cscmake.variant(Host.WINDOWS, OsVersion.WINDOWS_10, X64, Compiler.MSVC, Generator.VISUAL_STUDIO_2022),
)


def create_recipe() -> Recipe:
    return Recipe(name="variants", steps=tuple(Step(id="build", scope=PerVariant(v)) for v in VARIANTS))
"""
GCC = "csv1-linux-ubuntu22.04-x64-generic-gcc-default-ninjamulticonfig"
MSVC = "csv1-windows-v10-x64-generic-msvc-default-msvc2022"


def test_the_variants_of_this_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ubuntu = HostPlatform(
        host=Host.LINUX,
        os_version=OsVersion.UBUNTU_22_04,
        architecture=Architecture.X64,
        compilers=frozenset({Compiler.GCC, Compiler.CLANG}),
        generators=frozenset({Generator.NINJA_MULTI_CONFIG}),
    )
    monkeypatch.setattr(host_probe, "probe", lambda: ubuntu)
    script = tmp_path / "variants_project.py"
    script.write_text(VARIANTS, encoding="utf-8")

    def cli(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        return main(["--recipe", str(script), *argv], out=out, err=err), out.getvalue(), err.getvalue()

    code, text, _ = cli("describe")
    assert code == ExitCode.OK and "variants: 2 of 3 run on this host:" in text
    assert f"not here:\n  {MSVC}: another operating system\n" in text
    code, text, _ = cli("describe", "-p", "all", "--compiler", "clang")
    assert code == ExitCode.OK and f"- build [{GCC}]" in text and f"- build [{MSVC}]" in text
    assert "its variant is not chosen" in text and "its variant does not run on this host" in text
    for option, word, message in (
        ("--variant", MSVC, "does not run here"),
        ("--variant", "nope", "no variant nope"),
        ("--compiler", "msvc", "no variant of compiler msvc runs on this host"),
    ):
        code, _, err = cli("run", option, word)
        assert code == ExitCode.INVALID and message in err, word
    assert cli("run", "--compiler", "nope")[0] == ExitCode.INVALID
