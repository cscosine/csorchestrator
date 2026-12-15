"""The retry workflow, beside a generated one (``<workflow>-retry.yml``): the jobs GitHub had no runner for, run again.

Such a job (macOS, mostly) is cancelled after about 17 minutes, without a step, and its run fails; GitHub runs a job
again only once its whole run has ended. This workflow looks at the failed runs of the last days when a run ends (one it
started again too) and by a timer, in case an end was missed. It starts a run again, the jobs that passed kept, only if
jobs were lost that way and nothing else failed. Left as they are: a run with a real failure, one cancelled by someone,
one already started again, one with a newer run of the same workflow, event and branch, one with no retries left (a
warning). Plain bash and ``gh`` on the runner: no checkout, no secret, no csorchestrator.

GitHub reads it from the default branch only; from there it covers the runs of every branch and tag."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result

RETRY_SUFFIX = "-retry"
"""Added to the workflow's name, and to its file's."""
RETRY_RUNNER = "ubuntu-latest"
RETRY_JOB = "no-runner"
DAYS = 2
"""How old a run can be."""
MOST_TIMES = 50
"""How many times GitHub lets a run be started again."""
_MINUTE = 7
"""The timer's first minute: GitHub delays or drops the timers of the busy ones (:00, :30)."""
_HOUR = 60


class GitHubRetryCode(StrEnum):
    TIMES = "github.retry.times"


class Every(Enum):
    """How often the timer looks, in minutes: what a GitHub cron can say evenly, five minutes at least. The end of a run
    is what starts a retry; the timer is for one that was missed."""

    MINUTES_5 = 5
    MINUTES_10 = 10
    MINUTES_15 = 15
    MINUTES_20 = 20
    MINUTES_30 = 30
    HOUR = 60
    HOURS_2 = 120

    def cron(self) -> str:
        minutes = ",".join(str(m) for m in range(_MINUTE % self.value, _HOUR, self.value))
        hours = "*" if self.value <= _HOUR else f"*/{self.value // _HOUR}"
        return f"{minutes} {hours} * * *"


@dataclass(frozen=True, kw_only=True)
class WatchedWorkflow:
    """A workflow whose runs are started again."""

    name: str
    """Its ``name:``."""
    file: str
    """Its file in ``.github/workflows``."""
    gate: str | None = None
    """Its job that fails when another did not pass (one check for a ruleset): not a failure of its own."""


@dataclass(frozen=True, kw_only=True)
class Retry:
    """The retry workflow of a recipe: a run started again ``times`` at most, looked for ``every`` so often; ``also``:
    the repository's workflows written by hand it covers, beside the generated one."""

    times: int = 3
    every: Every = Every.HOUR
    also: tuple[WatchedWorkflow, ...] = ()


RETRIED = Retry()
"""A recipe that says nothing else."""


# WORKFLOWS: a line each, its file and then its gate, if any (a job's name may have spaces: the rest of the line)
_LOOK = """\
since=$(date -u -d "$DAYS days ago" +%Y-%m-%dT%H:%M:%SZ)
while read -r workflow gate; do
  runs=$(gh api -X GET "$REPO/actions/workflows/$workflow/runs" \\
    -f status=failure -f created=">=$since" -F per_page=50 \\
    --jq '.workflow_runs[] | "\\(.id) \\(.run_attempt) \\(.event) \\(.head_branch)"')
  while read -r run attempt event branch; do
    if [ -z "$run" ]; then continue; fi
    newest=$(gh api -X GET "$REPO/actions/workflows/$workflow/runs" \\
      -f branch="$branch" -f event="$event" -F per_page=1 --jq '.workflow_runs[0].id')
    if [ "$newest" != "$run" ]; then
      echo "$workflow $run ($branch): a newer run, $newest"
      continue
    fi
    failed=0
    lost=0
    jobs=$(gh api --paginate "$REPO/actions/runs/$run/jobs?per_page=100" \\
      --jq '.jobs[] | select(.conclusion != null) | "\\(.conclusion) \\(.id) \\(.name)"')
    while read -r conclusion id name; do
      case "$conclusion" in
        failure | timed_out)
          if [ "${name##* / }" != "$gate" ]; then failed=$((failed + 1)); fi
          ;;
        cancelled)
          why=$(gh api "$REPO/check-runs/$id/annotations" --jq '.[].message')
          if [[ "$why" == *"not acquired by Runner"* ]]; then lost=$((lost + 1)); fi
          ;;
      esac
    done <<< "$jobs"
    said="$workflow $run ($branch), attempt $attempt: $lost without a runner, $failed failed"
    if [ "$lost" -eq 0 ] || [ "$failed" -gt 0 ]; then
      echo "$said: left as it is"
    elif [ "$attempt" -gt "$RETRIES" ]; then
      echo "::warning::$said: no more retries, run it again by hand"
    else
      now=$(gh api "$REPO/actions/runs/$run" --jq '"\\(.status) \\(.run_attempt)"')
      if [ "$now" != "completed $attempt" ]; then
        echo "$said: already started again"
      elif gh api -X POST "$REPO/actions/runs/$run/rerun-failed-jobs" > /dev/null; then
        echo "::notice::$said: retry $attempt of $RETRIES started"
      else
        echo "::warning::$said: GitHub did not start it again"
      fi
    fi
  done <<< "$runs"
done <<< "$WORKFLOWS"
"""


def retry_workflow(retry: Retry, generated: WatchedWorkflow) -> Result[dict[str, object]]:
    """The retry workflow of the ``generated`` one and of those ``retry`` names."""
    if not 1 <= retry.times <= MOST_TIMES:
        message = f"a run started again {retry.times} times: from 1 to {MOST_TIMES}"
        return Result.failure([Diagnostic.error(GitHubRetryCode.TIMES, message, hint="retry=None turns it off")])
    watched = (generated, *retry.also)
    step = {
        "name": "Look for them",
        "shell": "bash",
        "env": {
            "GH_TOKEN": "${{ github.token }}",
            "REPO": "repos/${{ github.repository }}",
            "WORKFLOWS": _lines(watched),
            "RETRIES": str(retry.times),
            "DAYS": str(DAYS),
        },
        "run": _LOOK,
    }
    job = {
        "name": "Run again the jobs without a runner",
        "if": "github.event_name != 'workflow_run' || github.event.workflow_run.conclusion == 'failure'",
        "runs-on": RETRY_RUNNER,
        "steps": [step],
    }
    return Result.success(
        {
            "name": generated.name + RETRY_SUFFIX,
            "on": {
                "workflow_run": {"workflows": [w.name for w in watched], "types": ["completed"]},
                "schedule": [{"cron": retry.every.cron()}],
                "workflow_dispatch": {},
            },
            "permissions": {"actions": "write", "checks": "read"},
            # one at a time: two at once could both start the same run again
            "concurrency": {"group": generated.name + RETRY_SUFFIX, "cancel-in-progress": False},
            "jobs": {RETRY_JOB: job},
        }
    )


def _lines(watched: Sequence[WatchedWorkflow]) -> str:
    return "\n".join(w.file if w.gate is None else f"{w.file} {w.gate}" for w in watched)
