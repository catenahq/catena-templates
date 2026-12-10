"""The send step of app-dispatch.yml, run as bash over a scratch repository and its origin,
with a stub `gh` that records each call and answers the reads it is asked for."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CARRY = "https://github.com/o/r/actions/runs/7"
RUN_URL = "https://github.com/o/r/actions/runs/9"

pytestmark = pytest.mark.skipif(shutil.which("uv") is None, reason="the step runs the tools with uv")


def _step_script() -> str:
    doc = yaml.safe_load((ROOT / ".github/workflows/app-dispatch.yml").read_text())
    steps = doc["jobs"]["dispatch"]["steps"]
    return next(s["run"] for s in steps if s.get("name", "").startswith("Start the app tests"))


@pytest.fixture
def scene(tmp_path):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@x.test", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x.test"}
    repo, origin, bin_dir, runner = (tmp_path / n for n in ("repo", "origin.git", "bin", "runner"))
    for d in (repo, bin_dir, runner):
        d.mkdir()

    def git(*args, cwd=repo):
        return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                              text=True, env=env).stdout.strip()

    def commit(*files):
        for name in files:
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(path.read_text() + "x" if path.exists() else "x")
        git("add", "-A")
        git("commit", "-qm", ",".join(files))
        return git("rev-parse", "HEAD")

    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, env=env)
    git("init", "-q", "-b", "main")
    git("remote", "add", "origin", str(origin))
    shas = {"root": commit("README.md")}
    shas["web"] = commit("blueprints/web/docker-compose.yml")
    shas["mail"] = commit("blueprints/mail/docker-compose.yml")
    git("push", "-q", "origin", "main")
    git("fetch", "-q", "origin")
    calls = runner / "calls.txt"
    gh = bin_dir / "gh"
    # One line per call; the answers stand in for what --jq would print.
    gh.write_text(f'#!/bin/bash\necho "${{*//$\'\\n\'/ }}" >> "{calls}"\n'
                  'case "$*" in\n'
                  '  *"/status "*) echo "$HAD" ;;\n'
                  '  *"issues?state=open"*) echo "$ISSUE" ;;\n'
                  'esac\n')
    gh.chmod(0o755)

    def run(lines, *, branch="main", had="0", issue=""):
        calls.write_text("")
        (runner / "payloads.txt").write_text("".join(f"{line}\n" for line in lines))
        step_env = {**env, "PATH": f"{bin_dir}:{env['PATH']}", "RUNNER_TEMP": str(runner),
                    "TEMPLATES_ROOT": str(repo), "TOOLS": str(ROOT), "GH_TOKEN": "x", "READ_TOKEN": "",
                    "OWNER": "o", "BRANCH": branch, "DEFAULT_BRANCH": "main", "REPO_NAME": "r",
                    "RUN_URL": RUN_URL, "HAD": had, "ISSUE": issue}
        done = subprocess.run(["bash", "-c", _step_script()], cwd=repo, env=step_env,
                              capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stderr
        return done, calls.read_text().splitlines()

    return run, shas, git, commit


def _sent(calls, event="app-test"):
    """The commits the event was sent for, in order."""
    return [next(f.split("=", 1)[1] for f in c.split() if f.startswith("client_payload[sha]="))
            for c in calls if f"event_type={event}" in c]


def test_a_commit_of_main_that_is_its_app_s_last_change_is_sent(scene):
    run, shas, _, _ = scene
    _, calls = run([f"{shas['web']} {shas['root']} web - -", f"{shas['mail']} {shas['web']} mail - -"])
    assert _sent(calls) == [shas["web"], shas["mail"]]


def test_the_event_goes_to_the_repository_that_pushed_with_the_ids_as_a_json_array(scene):
    run, shas, _, _ = scene
    _, calls = run([f"{shas['web']} {shas['root']} web,mail - -"], branch="feat")
    sent = [c for c in calls if "event_type=app-test" in c]
    assert len(sent) == 1
    assert sent[0] == (f"api -X POST repos/o/r/dispatches -f event_type=app-test -f client_payload[sha]={shas['web']} "
                       '-f client_payload[ref]=feat -f client_payload[ids]=["web","mail"]')
    assert not any("ops" in c for c in calls)


def test_a_push_that_landed_after_the_checkout_makes_the_older_commit_of_its_app_stale(scene):
    run, shas, git, commit = scene
    again = commit("blueprints/web/docker-compose.yml")
    git("push", "-q", "origin", "main")
    # The checkout saw main before that push; the send reads main again.
    git("update-ref", "refs/remotes/origin/main", shas["mail"])
    done, calls = run([f"{shas['web']} {shas['root']} web - -", f"{shas['mail']} {shas['web']} mail - -"])
    assert _sent(calls) == [shas["mail"]]
    assert f"{shas['web']}: not sent, web changed again on main" in done.stdout
    assert git("rev-parse", "refs/remotes/origin/main") == again


def test_main_is_judged_as_the_checkout_saw_it_when_it_cannot_be_fetched(scene):
    run, shas, git, commit = scene
    commit("blueprints/web/docker-compose.yml")
    git("remote", "set-url", "origin", "/nonexistent/origin.git")
    done, calls = run([f"{shas['web']} {shas['root']} web - -"])
    assert _sent(calls) == [shas["web"]]
    assert "could not be fetched again" in done.stdout


def test_a_branch_other_than_main_is_sent_without_reading_main(scene):
    run, shas, git, _ = scene
    git("remote", "set-url", "origin", "/nonexistent/origin.git")
    done, calls = run([f"{shas['web']} {shas['root']} web - -"], branch="feat")
    assert _sent(calls) == [shas["web"]]
    assert "could not be fetched" not in done.stdout


@pytest.mark.parametrize("state, description", [
    ("success", "passed 1 app(s): web (the same change as run 7)"),
    ("failure", "failed: web (the same change as run 7)"),
])
def test_a_carried_verdict_is_posted_on_a_branch_commit_and_nothing_runs(scene, state, description):
    run, shas, _, _ = scene
    _, calls = run([f"{shas['web']} {shas['root']} web {CARRY} {state}"], branch="feat", issue="12")
    assert calls == [f"api -X POST repos/o/r/statuses/{shas['web']} -f state={state} -f context=app-tests "
                     f"-f target_url={CARRY} -f description={description}"]


def test_a_carried_pass_on_main_closes_the_app_s_issue_and_sends_it_to_be_tagged(scene):
    run, shas, _, _ = scene
    sha = shas["web"]
    done, calls = run([f"{sha} {shas['root']} web {CARRY} success"], issue="12")
    assert calls[0].startswith(f"api -X POST repos/o/r/statuses/{sha} -f state=success")
    assert "repos/o/r/issues?state=open&labels=app:web&per_page=50" in calls[1]
    assert calls[2] == f"api -X POST repos/o/r/issues/12/comments -f body=`web` passed at `{sha}`.  Run: {CARRY}"
    assert calls[3] == "api -X PATCH repos/o/r/issues/12 -f state=closed -f state_reason=completed"
    assert calls[4] == (f"api -X POST repos/o/r/dispatches -f event_type=app-passed -f client_payload[sha]={sha} "
                        f"-f client_payload[apps]=web -f client_payload[run]={CARRY}")
    assert "web: closed #12" in done.stdout
    assert _sent(calls) == []


def test_a_carried_pass_on_main_with_no_open_issue_is_still_sent_to_be_tagged(scene):
    run, shas, _, _ = scene
    _, calls = run([f"{shas['web']} {shas['root']} web {CARRY} success"])
    assert not any("PATCH" in c or "/comments" in c for c in calls)
    assert _sent(calls, "app-passed") == [shas["web"]]


def test_a_branch_commit_of_no_app_gets_a_success_unless_it_has_a_verdict(scene):
    run, shas, _, _ = scene
    _, calls = run([f"{shas['web']} {shas['root']} - - -"], branch="feat")
    assert calls[-1] == (f"api -X POST repos/o/r/statuses/{shas['web']} -f state=success -f context=app-tests "
                         f"-f target_url={RUN_URL} -f description=no app in scope")
    assert _sent(calls) == []
    done, calls = run([f"{shas['web']} {shas['root']} - - -"], branch="feat", had="1")
    assert not any(c.startswith("api -X POST") for c in calls)
    assert "keeps its app-tests verdict" in done.stdout
