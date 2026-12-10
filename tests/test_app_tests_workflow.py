"""app-tests.yml, the caller of contracts' app-tests workflow: its trigger, the inputs it passes
from the event, the permissions it grants and the secrets it withholds."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PAYLOAD = "github.event.client_payload"


def _doc():
    return yaml.safe_load((ROOT / ".github/workflows/app-tests.yml").read_text())


def _job():
    return _doc()["jobs"]["app-tests"]


def test_it_runs_on_the_event_app_test_and_grants_nothing_by_default():
    doc = _doc()
    assert doc[True] == {"repository_dispatch": {"types": ["app-test"]}}
    assert doc["permissions"] == {}
    assert list(doc["jobs"]) == ["app-tests"]


def test_it_calls_contracts_pinned_by_commit_with_exactly_the_permissions_its_jobs_ask_for():
    job = _job()
    assert re.fullmatch(r"catenahq/contracts/\.github/workflows/app-tests\.yml@[0-9a-f]{40}", job["uses"])
    assert job["permissions"] == {"contents": "read", "actions": "read"}


def test_the_inputs_come_from_the_event_on_a_github_hosted_runner():
    assert _job()["with"] == {
        "runs-on": "ubuntu-26.04",
        "ids": f"${{{{ {PAYLOAD}.ids }}}}",
        "sha": f"${{{{ {PAYLOAD}.sha }}}}",
        "ref": f"${{{{ {PAYLOAD}.ref }}}}",
        "attempt": f"${{{{ {PAYLOAD}.attempt || 1 }}}}",
        "prior": f"${{{{ {PAYLOAD}.prior || '' }}}}",
    }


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


def test_a_first_run_cancels_the_older_one_of_its_branch_and_a_retry_has_a_group_of_its_own():
    concurrency = _doc()["concurrency"]
    assert concurrency["cancel-in-progress"] is True
    group = " ".join(concurrency["group"].split())
    assert f"({PAYLOAD}.attempt || 1) == 1" in group
    assert f"{PAYLOAD}.ref == github.event.repository.default_branch" in group
    assert group.endswith("|| format('app-tests:run:{0}', github.run_id) }}")
