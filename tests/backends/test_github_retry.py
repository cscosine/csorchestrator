"""The retry workflow: what it watches and when, and its script as bash runs it, with a stand-in of ``gh`` that answers
from a file and keeps the runs started again."""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from csorchestrator.backends.github_retry import (
    RETRY_JOB,
    Every,
    GitHubRetryCode,
    Retry,
    WatchedWorkflow,
    retry_workflow,
)

DEMO = WatchedWorkflow(name="demo", file="demo.yml")
CI = WatchedWorkflow(name="CI", file="ci.yml", gate="all ok")
LOST = "The job was not acquired by Runner of type hosted even after multiple attempts"
BUSY = "Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times."
LINUX = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("jq") is None, reason="the job runs on Linux; the stand-in of gh uses jq"
)

GH = """\
#!{python}
import json, pathlib, subprocess, sys

args = sys.argv[1:]
state = json.loads(pathlib.Path({state!r}).read_text())
path = next(a for a in args if a.startswith("repos/")).split("?")[0].removeprefix("repos/me/demo/")
fields = dict(a.split("=", 1) for flag, a in zip(args, args[1:]) if flag in ("-f", "-F"))
if "POST" in args:
    with open({started!r}, "a") as f:
        f.write(path + "\\n")
    sys.exit(state["refuses"])
if "branch" in fields:
    path += "?newest"
done = subprocess.run(["jq", "-r", args[args.index("--jq") + 1]], input=json.dumps(state["answers"][path]), text=True)
sys.exit(done.returncode)
"""


@dataclass(frozen=True)
class Job:
    conclusion: str
    name: str = "build"
    why: str | None = None


PASSED = Job("success")
NO_RUNNER = Job("cancelled", "macos", LOST)


def _step(retry: Retry) -> Mapping[str, object]:
    workflow = retry_workflow(retry, DEMO).value
    assert workflow is not None
    jobs = workflow["jobs"]
    assert isinstance(jobs, dict)
    (step,) = jobs[RETRY_JOB]["steps"]
    assert isinstance(step, dict)
    return step


def _look(
    tmp_path: Path,
    *jobs: Job,
    workflow: WatchedWorkflow = DEMO,
    attempt: int = 1,
    newest: int = 1,
    now: tuple[str, int] | None = None,
    refuses: bool = False,
) -> tuple[str, list[str]]:
    """What the job says of the failed run 1 of ``workflow``, and what it started again; ``now``: the run's status and
    attempt when it is read again."""
    watched = (DEMO, CI)
    answers: dict[str, object] = {f"actions/workflows/{w.file}/runs": {"workflow_runs": []} for w in watched}
    run = {"id": 1, "run_attempt": attempt, "event": "push", "head_branch": "v1.0.0-rc1"}
    answers[f"actions/workflows/{workflow.file}/runs"] = {"workflow_runs": [run]}
    answers[f"actions/workflows/{workflow.file}/runs?newest"] = {"workflow_runs": [{"id": newest}]}
    listed = [{"id": i, "name": j.name, "conclusion": j.conclusion} for i, j in enumerate(jobs)]
    answers["actions/runs/1/jobs"] = {"jobs": listed}
    for i, job in enumerate(jobs):
        answers[f"check-runs/{i}/annotations"] = [{"message": m} for m in (job.why, BUSY) if m is not None]
    status, again = now or ("completed", attempt)
    answers["actions/runs/1"] = {"status": status, "run_attempt": again}
    state, started = tmp_path / "state.json", tmp_path / "started"
    state.write_text(json.dumps({"answers": answers, "refuses": int(refuses)}), encoding="utf-8")
    gh = tmp_path / "gh"
    gh.write_text(GH.format(python=sys.executable, state=str(state), started=str(started)), encoding="utf-8")
    gh.chmod(0o755)
    step = _step(Retry(times=3, also=(CI,)))
    given, script = step["env"], step["run"]
    assert isinstance(given, dict) and isinstance(script, str)
    env = {**os.environ, **given, "REPO": "repos/me/demo", "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}
    command = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script]
    done = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout, started.read_text().split() if started.is_file() else []


RERUN = ["actions/runs/1/rerun-failed-jobs"]


@LINUX
def test_only_lost_jobs_the_run_is_started_again(tmp_path: Path) -> None:
    said, started = _look(tmp_path, PASSED, NO_RUNNER, NO_RUNNER, Job("skipped", "release"))
    assert started == RERUN
    assert "demo.yml 1 (v1.0.0-rc1), attempt 1: 2 without a runner, 0 failed: retry 1 of 3 started" in said


@LINUX
@pytest.mark.parametrize("real", [Job("failure"), Job("timed_out")])
def test_with_a_real_failure_no_retry(tmp_path: Path, real: Job) -> None:
    said, started = _look(tmp_path, real, NO_RUNNER)
    assert started == [] and "1 without a runner, 1 failed: left as it is" in said


@LINUX
def test_cancelled_by_someone_no_retry(tmp_path: Path) -> None:
    said, started = _look(tmp_path, PASSED, Job("cancelled", "macos", "The operation was canceled."))
    assert started == [] and "0 without a runner, 0 failed: left as it is" in said


@LINUX
def test_a_newer_run_of_the_branch_is_the_one_that_counts(tmp_path: Path) -> None:
    said, started = _look(tmp_path, NO_RUNNER, newest=2)
    assert started == [] and "a newer run, 2" in said


@LINUX
@pytest.mark.parametrize("now", [("in_progress", 2), ("completed", 2)])
def test_started_again_meanwhile(tmp_path: Path, now: tuple[str, int]) -> None:
    said, started = _look(tmp_path, NO_RUNNER, now=now)
    assert started == [] and "already started again" in said


@LINUX
def test_the_last_retry_then_a_warning(tmp_path: Path) -> None:
    assert _look(tmp_path, NO_RUNNER, attempt=3)[1] == RERUN
    (tmp_path / "started").unlink()
    said, started = _look(tmp_path, NO_RUNNER, attempt=4)
    assert started == [] and said.startswith("::warning::") and "no more retries" in said


@LINUX
def test_github_refuses(tmp_path: Path) -> None:
    said, _ = _look(tmp_path, NO_RUNNER, refuses=True)
    assert said.startswith("::warning::") and "GitHub did not start it again" in said


@LINUX
def test_a_gate_is_not_a_failure_of_its_own(tmp_path: Path) -> None:
    """Of the workflow that has it only; its name may have spaces, and a caller's job before it."""
    gate = Job("failure", "checks / all ok")
    assert _look(tmp_path, NO_RUNNER, gate, workflow=CI)[1] == RERUN
    (tmp_path / "started").unlink()
    assert _look(tmp_path, NO_RUNNER, gate)[1] == []


def test_what_it_watches_and_when() -> None:
    workflow = retry_workflow(Retry(every=Every.MINUTES_20, also=(CI,)), DEMO).value
    assert workflow is not None and workflow["name"] == "demo-retry"
    assert workflow["on"] == {
        "workflow_run": {"workflows": ["demo", "CI"], "types": ["completed"]},
        "schedule": [{"cron": "7,27,47 * * * *"}],
        "workflow_dispatch": {},
    }
    assert workflow["permissions"] == {"actions": "write", "checks": "read"}
    by_default = retry_workflow(Retry(), DEMO).value
    assert by_default is not None and "'cron': '7 * * * *'" in str(by_default["on"])  # every hour
    env = _step(Retry(times=5))["env"]
    assert isinstance(env, dict) and env["RETRIES"] == "5" and env["WORKFLOWS"] == "demo.yml"


@pytest.mark.parametrize("every", Every)
def test_the_timer_keeps_away_from_the_busy_minutes(every: Every) -> None:
    first, hours, *rest = every.cron().split()
    minutes = [int(m) for m in first.split(",")]
    assert len(minutes) == max(60 // every.value, 1) and not {0, 30} & set(minutes)
    assert hours == ("*/2" if every is Every.HOURS_2 else "*") and rest == ["*", "*", "*"]
    assert all(b - a == every.value for a, b in zip(minutes, minutes[1:], strict=False))


@pytest.mark.parametrize("times", [0, 51])
def test_how_many_times(times: int) -> None:
    refused = retry_workflow(Retry(times=times), DEMO)
    assert refused.value is None and [d.code for d in refused.diagnostics] == [GitHubRetryCode.TIMES]
