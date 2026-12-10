"""app-tests.yml, the caller of contracts' app-tests workflow: its triggers, the scheduled rotation,
the inputs it passes from the event, the permissions it grants and the secrets it withholds."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PAYLOAD = "github.event.client_payload"


def _doc():
    return yaml.safe_load((ROOT / ".github/workflows/app-tests.yml").read_text())


def _job():
    return _doc()["jobs"]["app-tests"]


def test_it_runs_on_the_event_app_test_and_on_a_schedule_and_grants_nothing_by_default():
    doc = _doc()
    assert doc[True] == {"repository_dispatch": {"types": ["app-test"]}, "schedule": [{"cron": "43 1 * * *"}]}
    assert doc["permissions"] == {}
    assert list(doc["jobs"]) == ["nightly", "app-tests"]


def test_it_calls_contracts_pinned_by_commit_with_exactly_the_permissions_its_jobs_ask_for():
    job = _job()
    assert re.fullmatch(r"catenahq/contracts/\.github/workflows/app-tests\.yml@[0-9a-f]{40}", job["uses"])
    assert job["permissions"] == {"contents": "read", "actions": "read"}


def test_the_inputs_come_from_the_event_or_the_schedule_on_a_github_hosted_runner():
    def pick(schedule, dispatch):
        return f"${{{{ github.event_name == 'schedule' && {schedule} || {PAYLOAD}.{dispatch} }}}}"

    assert _job()["with"] == {
        "runs-on": "ubuntu-26.04",
        "ids": pick("needs.nightly.outputs.ids", "ids"),
        "sha": pick("github.sha", "sha"),
        "ref": pick("github.ref_name", "ref"),
        "attempt": f"${{{{ {PAYLOAD}.attempt || 1 }}}}",
        "prior": f"${{{{ {PAYLOAD}.prior || '' }}}}",
        "carry": f"${{{{ {PAYLOAD}.carry || '' }}}}",
        "post-status": f"${{{{ github.event_name == 'repository_dispatch' && {PAYLOAD}.post_status != 'false' }}}}",
    }


def test_the_call_waits_for_the_rotation_and_runs_when_there_is_none():
    job = _job()
    assert job["needs"] == "nightly"
    assert job["if"] == "${{ !cancelled() && needs.nightly.result != 'failure' }}"


def test_the_docker_hub_login_reaches_no_adopt_or_agent_branch_and_the_app_secrets_go_as_they_are():
    secrets = _job()["secrets"]
    assert set(secrets) == {"DOCKERHUB_USERNAME", "DOCKERHUB_TOKEN", "RENOVATE_APP_CLIENT_ID",
                            "RENOVATE_APP_PRIVATE_KEY"}
    for name in ("DOCKERHUB_USERNAME", "DOCKERHUB_TOKEN"):
        value = " ".join(secrets[name].split())
        assert value == (f"${{{{ !startsWith({PAYLOAD}.ref, 'adopt/') && !startsWith({PAYLOAD}.ref, 'agent/') "
                         f"&& secrets.{name} || '' }}}}")
    for name in ("RENOVATE_APP_CLIENT_ID", "RENOVATE_APP_PRIVATE_KEY"):
        assert secrets[name] == f"${{{{ secrets.{name} }}}}"


def test_a_first_run_cancels_the_older_one_of_its_branch_and_a_retry_or_the_schedule_has_a_group_of_its_own():
    concurrency = _doc()["concurrency"]
    assert concurrency["cancel-in-progress"] is True
    group = " ".join(concurrency["group"].split())
    assert group.startswith(f"${{{{ github.event_name == 'repository_dispatch' && ({PAYLOAD}.attempt || 1) == 1")
    assert f"{PAYLOAD}.ref == github.event.repository.default_branch" in group
    assert group.endswith("|| format('app-tests:run:{0}', github.run_id) }}")


def test_the_rotation_runs_on_the_schedule_alone_and_hands_its_three_apps_to_the_call(tmp_path):
    job = _doc()["jobs"]["nightly"]
    assert job["if"] == "github.event_name == 'schedule'"
    assert job["permissions"] == {"contents": "read"}
    assert job["outputs"] == {"ids": "${{ steps.select.outputs.ids }}"}
    step = next(s for s in job["steps"] if s.get("id") == "select")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text('#!/bin/bash\necho "$*" > "$ARGS"\necho \'["a", "b-2"]\'\n')
    uv.chmod(0o755)
    out = tmp_path / "out"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(out),
           "ARGS": str(tmp_path / "args")}
    done = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "args").read_text() == "run build/versions.py nightly --count 3\n"
    assert out.read_text() == 'ids=["a", "b-2"]\n'
