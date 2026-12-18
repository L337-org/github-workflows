"""Behaviour of the shared workflow that re-runs jobs which got no runner.

The step's script is read out of its workflow file and run under bash with the environment GitHub
would give it, against a stand-in for `gh` on PATH that answers each API path from a file and
records every call.  So what is tested is the script that ships.  What this cannot test: the
GitHub expressions that fill the environment, the job's `if:`, and GitHub itself.
"""

import json
import os
import pathlib
import stat
import subprocess
import textwrap

import pytest
import yaml
from conftest import load_hygiene

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "rerun-without-runner.yaml"
NO_RUNNER = (
    "The job was not acquired by Runner of type hosted even after multiple attempts"
)

# Answers `gh api <path>` with the file named after the path's last segments, applying --jq
# with jq, and fails with the file's text if a matching .fail file exists.  Every call is
# appended to gh.calls.
GH = textwrap.dedent("""\
    #!/usr/bin/env bash
    printf '%s\\n' "$*" >> "$STUB_DIR/gh.calls"
    path="" ; filter="" ; method=GET ; paginate=""
    while [ $# -gt 0 ]; do
      case "$1" in
        api) ;;
        --paginate) paginate=1 ;;
        --jq) filter="$2"; shift ;;
        --method) method="$2"; shift ;;
        *) path="$1" ;;
      esac
      shift
    done
    key=$(printf '%s' "$method $path" | tr -c 'A-Za-z0-9' '_')
    if [ -e "$STUB_DIR/answers/$key.fail" ]; then cat "$STUB_DIR/answers/$key.fail" >&2; exit 1; fi
    body=$(cat "$STUB_DIR/answers/$key" 2>/dev/null || echo '{}')
    if [ -n "$filter" ]; then jq -r "$filter" <<<"$body"; else printf '%s' "$body"; fi
    if [ -n "$paginate" ] && [ -e "$STUB_DIR/answers/$key.page2" ]; then
      jq -r "$filter" < "$STUB_DIR/answers/$key.page2"
    fi
""")

REPO = "L337-org/quaffed"
RUN = "123"
RUN_NUMBER = "40"
WORKFLOW_ID = "7"
NEWEST = f"repos/{REPO}/actions/workflows/{WORKFLOW_ID}/runs?branch=feature%2Fx&event=push&per_page=1"


def key(method, path):
    return "".join(c if c.isalnum() else "_" for c in f"{method} {path}")


def step_script():
    document = yaml.safe_load(WORKFLOW.read_text())
    (job,) = document["jobs"].values()
    (step,) = [s for s in job["steps"] if "run" in s]
    return step["run"]


@pytest.fixture
def stubs(tmp_path):
    path = tmp_path / "gh"
    path.write_text(GH)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "answers").mkdir()
    return tmp_path


def answer(stubs, path, body, method="GET", fail=False):
    name = key(method, path) + (".fail" if fail else "")
    (stubs / "answers" / name).write_text(body if isinstance(body, str) else json.dumps(body))


def jobs(stubs, *entries, attempt=1, page2=()):
    """Answer the jobs listing; each entry is (id, name, conclusion) or (id, name, conclusion, runner_id)."""
    def listing(items):
        return {"jobs": [
            {"id": e[0], "name": e[1], "conclusion": e[2], "runner_id": e[3] if len(e) > 3 else None}
            for e in items
        ]}
    path = f"repos/{REPO}/actions/runs/{RUN}/attempts/{attempt}/jobs?per_page=100"
    answer(stubs, path, listing(entries))
    if page2:
        (stubs / "answers" / (key("GET", path) + ".page2")).write_text(json.dumps(listing(page2)))


def notes(stubs, job_id, *messages):
    answer(stubs, f"repos/{REPO}/check-runs/{job_id}/annotations", [{"message": m} for m in messages])


def run(stubs, attempts="2", attempt="1", event="workflow_run", trigger="push"):
    output = stubs / "output"
    output.write_text("")
    env = {
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "STUB_DIR": str(stubs),
        "GITHUB_OUTPUT": str(output),
        "GH_TOKEN": "unused",
        "EVENT_NAME": event,
        "REPO": REPO,
        "WORKFLOW": "Release",
        "RUN_ID": RUN,
        "RUN_ATTEMPT": attempt,
        "RUN_URL": f"https://github.com/{REPO}/actions/runs/{RUN}",
        "ATTEMPTS": attempts,
        "RUN_NUMBER": RUN_NUMBER,
        "WORKFLOW_ID": WORKFLOW_ID,
        "BRANCH": "feature/x",
        "TRIGGER": trigger,
    }
    result = subprocess.run(
        ["bash", "-c", step_script()], env=env, capture_output=True, text=True, timeout=30,
    )
    started = dict(
        line.split("=", 1) for line in output.read_text().splitlines() if "=" in line
    ).get("started", "false")
    calls = (stubs / "gh.calls").read_text() if (stubs / "gh.calls").exists() else ""
    return result, started, calls


RERUN = f"--method POST repos/{REPO}/actions/runs/{RUN}/rerun-failed-jobs"


def test_a_job_that_got_no_runner_is_re_run(stubs):
    jobs(stubs, (1, "Preflight", "success"), (2, "Package / macOS archive", "cancelled"),
         (3, "Attach the packages", "skipped"))
    notes(stubs, 2, "Due to capacity constraints, jobs may queue longer.", NO_RUNNER)
    result, started, calls = run(stubs)
    assert result.returncode == 0, result.stderr
    assert started == "true"
    assert RERUN in calls
    assert "Re-ran the jobs of Release that got no runner" in result.stdout
    assert "as attempt 2" in result.stdout


def test_every_job_that_got_no_runner_is_re_run_together(stubs):
    jobs(stubs, (2, "Test (macos-latest)", "cancelled"), (3, "Smoke (macos-latest)", "cancelled"))
    notes(stubs, 2, NO_RUNNER)
    notes(stubs, 3, NO_RUNNER)
    result, started, calls = run(stubs)
    assert started == "true" and calls.count("rerun-failed-jobs") == 1


@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "action_required", "stale"])
def test_a_real_failure_beside_it_stops_the_re_run(stubs, conclusion):
    jobs(stubs, (2, "Package / macOS archive", "cancelled"), (4, "Test", conclusion))
    notes(stubs, 2, NO_RUNNER)
    result, started, calls = run(stubs)
    assert result.returncode == 0, result.stderr
    assert started == "false" and "rerun-failed-jobs" not in calls
    assert f"Test in Release ended {conclusion}" in result.stdout


def test_a_job_cancelled_for_another_reason_is_not_re_run(stubs):
    jobs(stubs, (2, "Package / macOS archive", "cancelled"))
    notes(stubs, 2, "The operation was canceled.")
    result, started, calls = run(stubs)
    assert started == "false" and "rerun-failed-jobs" not in calls
    assert "no sign that a runner was missing" in result.stdout


def test_a_real_failure_on_a_later_page_stops_the_re_run(stubs):
    jobs(stubs, (2, "Package / macOS archive", "cancelled"), page2=[(150, "Test 150", "failure")])
    notes(stubs, 2, NO_RUNNER)
    result, started, calls = run(stubs)
    assert "--paginate" in calls
    assert started == "false" and "rerun-failed-jobs" not in calls
    assert "Test 150 in Release ended failure" in result.stdout


def test_a_job_that_had_a_runner_is_not_re_run_even_with_the_phrase(stubs):
    jobs(stubs, (2, "Package / macOS archive", "cancelled", 1000042904))
    notes(stubs, 2, NO_RUNNER)
    result, started, calls = run(stubs)
    assert started == "false" and "rerun-failed-jobs" not in calls
    assert "was cancelled after a runner took it" in result.stdout


@pytest.mark.parametrize("newest, expected", [("41", "false"), ("40", "true"), (None, "true")])
def test_a_run_a_newer_one_has_replaced_is_not_re_run(stubs, newest, expected):
    jobs(stubs, (2, "Package / macOS archive", "cancelled"))
    notes(stubs, 2, NO_RUNNER)
    answer(stubs, NEWEST, {"workflow_runs": [{"run_number": int(newest)}] if newest else []})
    result, started, calls = run(stubs)
    assert NEWEST in calls
    assert started == expected and (("rerun-failed-jobs" in calls) == (expected == "true"))
    if expected == "false":
        assert "run 41 of Release on feature/x has replaced run 40" in result.stdout


@pytest.mark.parametrize("trigger", ["workflow_dispatch", "schedule", "release"])
def test_a_newer_run_does_not_stop_the_re_run_of_other_triggers(stubs, trigger):
    jobs(stubs, (2, "Package / macOS archive", "cancelled"))
    notes(stubs, 2, NO_RUNNER)
    result, started, calls = run(stubs, trigger=trigger)
    assert "actions/workflows" not in calls
    assert started == "true" and "rerun-failed-jobs" in calls


def test_a_pull_request_run_a_newer_one_has_replaced_is_not_re_run(stubs):
    jobs(stubs, (2, "Test (macos-latest)", "cancelled"))
    notes(stubs, 2, NO_RUNNER)
    answer(stubs, NEWEST.replace("event=push", "event=pull_request"), {"workflow_runs": [{"run_number": 41}]})
    result, started, calls = run(stubs, trigger="pull_request")
    assert started == "false" and "rerun-failed-jobs" not in calls


def test_a_run_whose_replacement_cannot_be_told_is_not_re_run(stubs):
    jobs(stubs, (2, "Package / macOS archive", "cancelled"))
    notes(stubs, 2, NO_RUNNER)
    answer(stubs, NEWEST, "HTTP 502", fail=True)
    result, started, calls = run(stubs)
    assert started == "false" and "rerun-failed-jobs" not in calls
    assert "could not be told: HTTP 502" in result.stdout


def test_one_job_without_the_sign_stops_the_re_run_of_all(stubs):
    jobs(stubs, (2, "Test (macos-latest)", "cancelled"), (3, "Test (ubuntu-latest)", "cancelled"))
    notes(stubs, 2, NO_RUNNER)
    notes(stubs, 3)
    result, started, calls = run(stubs)
    assert started == "false" and "rerun-failed-jobs" not in calls


@pytest.mark.parametrize("attempt,attempts,rerun", [
    ("1", "2", True), ("2", "2", True), ("3", "2", False), ("1", "0", False),
])
def test_the_number_of_re_runs_is_capped(stubs, attempt, attempts, rerun):
    jobs(stubs, (2, "Package / macOS archive", "cancelled"), attempt=int(attempt))
    notes(stubs, 2, NO_RUNNER)
    result, started, calls = run(stubs, attempts=attempts, attempt=attempt)
    assert result.returncode == 0, result.stderr
    assert (started == "true") is rerun
    assert ("rerun-failed-jobs" in calls) is rerun
    if not rerun:
        assert f"is past the {attempts} re-run(s) allowed" in result.stdout


def test_nothing_failed_means_nothing_to_re_run(stubs):
    jobs(stubs, (1, "Build", "success"), (2, "Docs", "skipped"))
    result, started, calls = run(stubs)
    assert started == "false" and "rerun-failed-jobs" not in calls
    assert "no job of run" in result.stdout


def test_jobs_that_cannot_be_listed_are_not_guessed_at(stubs):
    answer(stubs, f"repos/{REPO}/actions/runs/{RUN}/attempts/1/jobs?per_page=100",
           "HTTP 502: Bad Gateway", fail=True)
    result, started, calls = run(stubs)
    assert result.returncode == 0
    assert started == "false" and "rerun-failed-jobs" not in calls
    assert "could not be listed" in result.stdout and "HTTP 502" in result.stdout


def test_annotations_that_cannot_be_read_are_not_guessed_at(stubs):
    jobs(stubs, (2, "Package / macOS archive", "cancelled"))
    answer(stubs, f"repos/{REPO}/check-runs/2/annotations", "HTTP 403: Resource not accessible",
           fail=True)
    result, started, calls = run(stubs)
    assert result.returncode == 0
    assert started == "false" and "rerun-failed-jobs" not in calls
    assert "could not be read" in result.stdout and "HTTP 403" in result.stdout


def test_a_refused_re_run_fails_naming_why(stubs):
    jobs(stubs, (2, "Package / macOS archive", "cancelled"))
    notes(stubs, 2, NO_RUNNER)
    answer(stubs, f"repos/{REPO}/actions/runs/{RUN}/rerun-failed-jobs",
           "HTTP 403: Resource not accessible by integration", method="POST", fail=True)
    result, started, _ = run(stubs)
    assert result.returncode == 1
    assert started == "false"
    assert "HTTP 403: Resource not accessible by integration" in result.stderr


@pytest.mark.parametrize("attempts", ["", "two", "-1", "1.5"])
def test_attempts_that_are_not_a_whole_number_fail(stubs, attempts):
    result, started, calls = run(stubs, attempts=attempts)
    assert result.returncode == 1 and started == "false" and calls == ""
    assert "not a whole number" in result.stderr


def test_called_from_another_event_fails(stubs):
    result, started, calls = run(stubs, event="push")
    assert result.returncode == 1 and calls == ""
    assert "was called from a `push` event" in result.stderr


def test_the_caller_must_grant_what_the_job_asks_for():
    document = yaml.safe_load(WORKFLOW.read_text())
    (job,) = document["jobs"].values()
    assert job["permissions"] == {"actions": "write", "checks": "read"}


def watcher(rerun=None, slack=None):
    rerun_job = {
        "uses": "L337-org/github-workflows/.github/workflows/rerun-without-runner.yaml@v2",
        "permissions": {"actions": "write", "checks": "read"},
        "with": {"attempts": 2},
    }
    slack_job = {
        "needs": "rerun",
        "if": "${{ !cancelled() && needs.rerun.outputs.started != 'true' }}",
        "uses": "L337-org/github-workflows/.github/workflows/slack-on-failure.yaml@v2",
        "with": {"channel": "#l337-org", "events": "[]"},
        "secrets": {"SLACK_BOT_TOKEN": "x"},
    }
    rerun_job.update(rerun or {})
    slack_job.update(slack or {})
    jobs = {"rerun": {k: v for k, v in rerun_job.items() if v is not None},
            "slack": {k: v for k, v in slack_job.items() if v is not None}}
    return [(".github/workflows/report-failures.yaml", {"jobs": jobs})]


@pytest.mark.parametrize("rerun,slack,found", [
    ({}, {}, []),
    ({}, {"needs": ["build", "rerun"]}, []),
    ({"with": None}, {}, ["without a `with: attempts:`"]),
    ({"permissions": None}, {}, ["without granting `actions: write` and `checks: read`"]),
    ({"permissions": {"actions": "read", "checks": "read"}}, {}, ["without granting"]),
    ({"permissions": {"actions": "write"}}, {}, ["without granting"]),
    ({}, {"needs": None}, ["without waiting for it"]),
    ({}, {"if": None}, ["without waiting for it"]),
    ({}, {"if": "${{ needs.rerun.outputs.started != 'true' }}"}, ["without waiting for it"]),
    ({}, {"if": "${{ !cancelled() }}"}, ["without waiting for it"]),
    ({}, {"if": "${{ !cancelled() && needs.rerun.outputs.started == 'true' }}"}, ["without waiting for it"]),
    ({}, {"if": "${{ !cancelled()&&needs.rerun.outputs.started!='true' }}"}, []),
])
def test_hygiene_holds_the_watcher_wiring(rerun, slack, found):
    findings = load_hygiene().rerun_call_findings(watcher(rerun, slack))
    assert len(findings) == len(found), findings
    for finding, expected in zip(findings, found):
        assert expected in finding


def test_hygiene_ignores_a_watcher_that_does_not_re_run():
    documents = [(".github/workflows/report-failures.yaml", {"jobs": {"slack": {
        "uses": "L337-org/github-workflows/.github/workflows/slack-on-failure.yaml@v2",
    }}})]
    assert load_hygiene().rerun_call_findings(documents) == []
