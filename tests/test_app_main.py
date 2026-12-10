"""app-main.yml and the app-ci gate on a tag: the steps run as bash over a scratch
repository with a stub `gh`, and the workflow files are checked for their shape."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
RUN = "https://github.com/o/r/actions/runs/5"

needs_uv = pytest.mark.skipif(shutil.which("uv") is None, reason="the step runs the tools with uv")


def _doc(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _step(name, job, prefix):
    steps = _doc(name)["jobs"][job]["steps"]
    return next(s for s in steps if s.get("name", "").startswith(prefix))


@pytest.fixture
def scratch(tmp_path):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@x.test", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x.test"}
    repo, bin_dir, runner = tmp_path / "repo", tmp_path / "bin", tmp_path / "runner"
    for d in (repo, bin_dir, runner):
        d.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                              text=True, env=env).stdout.strip()

    def commit(*files):
        for name in files:
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(path.read_text() + "x" if path.exists() else "x")
        git("add", "-A")
        git("commit", "-qm", ",".join(files) or "empty", *([] if files else ["--allow-empty"]))
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    gh = bin_dir / "gh"
    gh.write_text('#!/bin/bash\n'
                  'case "$*" in\n'
                  '  *-X\\ POST*) printf "%s\\n" "$*" >> "$RUNNER_TEMP/posted.txt" ;;\n'
                  '  */jobs*)\n'
                  '    reads=$(( $(cat "$RUNNER_TEMP/jobs-reads" 2>/dev/null || echo 0) + 1 ))\n'
                  '    echo "$reads" > "$RUNNER_TEMP/jobs-reads"\n'
                  '    if [ "$reads" -gt 1 ] && [ -n "${JOBS_LATER+x}" ]; then printf "%b" "$JOBS_LATER"; else printf "%b" "$JOBS"; fi ;;\n'
                  '  */statuses*) printf "%b\\n" "$STATUS" ;;\n'
                  'esac\n')
    gh.chmod(0o755)
    sleep = bin_dir / "sleep"
    sleep.write_text("#!/bin/bash\nexit 0\n")
    sleep.chmod(0o755)

    def run(script, **extra):
        out = runner / "output.txt"
        out.write_text("")
        step_env = {**env, "PATH": f"{bin_dir}:{env['PATH']}", "RUNNER_TEMP": str(runner),
                    "GITHUB_OUTPUT": str(out), "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "5",
                    "TEMPLATES_ROOT": str(repo), "TOOLS": str(ROOT), "REPO": "o/r", "RUN_URL": RUN,
                    "GH_TOKEN": "x", **extra}
        done = subprocess.run(["bash", "-c", script], cwd=repo, env=step_env, capture_output=True,
                              text=True, check=False)
        values = dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line)
        return done, values

    return run, git, commit, runner


# list

def _list(scratch, before, sha):
    run, *_ = scratch
    return run(_step("app-main.yml", "list", "The commits")["run"], BEFORE=before, SHA=sha,
               EVENT="push", APPS="", REF="refs/heads/main")


def _entry(sha, parent, check=None, apps=""):
    return f'{{"sha":"{sha}","parent":"{parent}","check":"{check or sha}","apps":"{apps}"}}'


def test_list_names_the_first_parent_commits_oldest_first_with_their_parents(scratch):
    _, git, commit, _ = scratch
    root = commit("a.txt")
    one = commit("b.txt")
    git("checkout", "-q", "-b", "side")
    commit("side.txt")
    git("checkout", "-q", "main")
    two = commit("c.txt")
    git("merge", "--no-ff", "-qm", "merge", "side")
    head = git("rev-parse", "HEAD")
    done, out = _list(scratch, root, head)
    assert done.returncode == 0, done.stderr
    assert out["shas"].split() == [one, two, head]
    assert out["commits"] == f"[{_entry(one, root)},{_entry(two, one)},{_entry(head, two)}]"


@pytest.mark.parametrize("before", ["0" * 40, "f" * 40])
def test_list_takes_the_head_alone_when_the_before_is_zero_or_unknown(scratch, before):
    _, _, commit, _ = scratch
    parent = commit("a.txt")
    head = commit("b.txt")
    done, out = _list(scratch, before, head)
    assert done.returncode == 0, done.stderr
    assert out["shas"] == head
    assert out["commits"] == f"[{_entry(head, parent)}]"


def test_list_is_empty_when_the_push_adds_no_commit(scratch):
    _, _, commit, _ = scratch
    commit("a.txt")
    head = commit("b.txt")
    done, out = _list(scratch, head, head)
    assert done.returncode == 0, done.stderr
    assert out["commits"] == "[]"


def test_list_fetches_a_before_a_force_push_left_unreachable(scratch, tmp_path):
    run, git, commit, _ = scratch
    root = commit("a.txt")
    origin = tmp_path / "origin"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "repo"), str(origin)], check=True, capture_output=True)
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@x.test", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x.test"}
    (origin / "old.txt").write_text("x")
    for args in (("config", "uploadpack.allowAnySHA1InWant", "true"), ("add", "-A"), ("commit", "-qm", "old")):
        subprocess.run(["git", "-C", str(origin), *args], check=True, capture_output=True, env=env)
    old = subprocess.run(["git", "-C", str(origin), "rev-parse", "HEAD"], check=True, capture_output=True,
                         text=True).stdout.strip()
    git("remote", "add", "origin", str(origin))
    one = commit("b.txt")
    two = commit("c.txt")
    done, out = _list(scratch, old, two)
    assert done.returncode == 0, done.stderr
    assert out["shas"].split() == [one, two]
    assert out["commits"].startswith(f"[{_entry(one, root)}")


def test_list_fails_above_256_commits(scratch):
    _, git, commit, _ = scratch
    root = commit("a.txt")
    for _ in range(257):
        commit()
    done, out = _list(scratch, root, git("rev-parse", "HEAD"))
    assert done.returncode == 1
    assert "at most 256" in done.stdout
    assert "commits" not in out


# list, by hand with named apps

def _again(scratch, apps, ref="refs/heads/main"):
    run, git, *_ = scratch
    return run(_step("app-main.yml", "list", "The commits")["run"], BEFORE="", SHA=git("rev-parse", "HEAD"),
               EVENT="workflow_dispatch", APPS=apps, REF=ref)


def _app_files(app):
    return (f"blueprints/{app}/docker-compose.yml", f"blueprints/{app}/logo.png")


def _two_apps(scratch):
    """root, web, api, notes. Returns (root, web, api, head)."""
    _, _, commit, _ = scratch
    root = commit("README.md")
    web = commit(*_app_files("web"))
    api = commit(*_app_files("api"))
    return root, web, api, commit("notes.txt")


@needs_uv
def test_named_apps_are_judged_again_from_their_last_change_with_the_head_as_the_checked_commit(scratch):
    root, web, api, head = _two_apps(scratch)
    done, out = _again(scratch, "api,web")
    assert done.returncode == 0, done.stderr
    assert out["shas"].split() == [api, web]
    assert out["commits"] == f"[{_entry(api, web, head, 'api')},{_entry(web, root, head, 'web')}]"


@needs_uv
def test_a_duplicate_app_is_judged_once(scratch):
    _, web, _, head = _two_apps(scratch)
    done, out = _again(scratch, "web,web")
    assert done.returncode == 0, done.stderr
    assert out["shas"] == web
    assert out["commits"].count('"apps"') == 1


@needs_uv
def test_an_app_main_does_not_hold_is_refused(scratch):
    _two_apps(scratch)
    done, out = _again(scratch, "web,ghost")
    assert done.returncode == 1
    assert "ghost is not an app of main" in done.stdout
    assert "commits" not in out


@needs_uv
@pytest.mark.parametrize("apps", ["Web", "web,,api", "web,", ",web", "web;ls", "-web", "web api", ""])
def test_apps_that_are_not_plain_slugs_are_refused(scratch, apps):
    _two_apps(scratch)
    done, out = _again(scratch, apps)
    assert done.returncode == 1
    assert "plain app ids" in done.stdout
    assert "commits" not in out


@needs_uv
def test_a_ref_other_than_main_is_refused(scratch):
    _two_apps(scratch)
    done, out = _again(scratch, "web", ref="refs/heads/side")
    assert done.returncode == 1
    assert "main only" in done.stdout
    assert "commits" not in out


@needs_uv
def test_an_app_whose_last_change_touches_two_apps_is_refused(scratch):
    _, _, commit, _ = scratch
    commit("README.md")
    commit(*_app_files("web"), *_app_files("api"))
    done, out = _again(scratch, "web")
    assert done.returncode == 1
    assert "more than one app" in done.stdout
    assert "commits" not in out


@needs_uv
def test_an_app_whose_last_change_is_the_first_commit_is_refused(scratch):
    _, _, commit, _ = scratch
    commit(*_app_files("web"))
    done, out = _again(scratch, "web")
    assert done.returncode == 1
    assert "no last change with a parent" in done.stdout


# verdict

SHA_A, SHA_B, SHA_C = "a" * 40, "b" * 40, "c" * 40


def _jobs(*rows):
    return "".join(f"{name}\\t{conclusion}\\n" for name, conclusion in rows)


def _verdict(scratch, jobs, shas=(SHA_A, SHA_B, SHA_C), **extra):
    run, _, _, runner = scratch
    done, out = run(_step("app-main.yml", "verdict", "Post app-ci")["run"], JOBS=jobs, SHAS=" ".join(shas),
                    **extra)
    posted = (runner / "posted.txt").read_text().splitlines() if (runner / "posted.txt").exists() else []
    return done, out, posted


def test_verdict_posts_app_ci_on_each_commit_and_lists_the_passing_ones_in_order(scratch):
    jobs = _jobs(
        (f"app-ci {SHA_A} / scope", "success"), (f"app-ci {SHA_A} / app-checks", "success"),
        (f"app-ci {SHA_A} / make and app checker", "success"),
        (f"app-ci {SHA_B} / scope", "success"), (f"app-ci {SHA_B} / app-checks", "failure"),
        (f"app-ci {SHA_C} / scope", "success"), (f"app-ci {SHA_C} / app-checks", "success"),
    )
    done, out, posted = _verdict(scratch, jobs)
    assert done.returncode == 0, done.stderr
    assert out["passed"] == f"{SHA_A} {SHA_C}"
    assert len(posted) == 3
    assert f"repos/o/r/statuses/{SHA_A}" in posted[0]
    assert "state=success" in posted[0] and "context=app-ci" in posted[0]
    assert "description=app-ci passed" in posted[0] and f"target_url={RUN}" in posted[0]
    assert "state=failure" in posted[1] and "description=app-ci failed: app-checks" in posted[1]
    assert "state=success" in posted[2]


@pytest.mark.parametrize("scope,checks", [
    ("cancelled", "success"), ("success", "cancelled"), ("skipped", "success"), ("", "success"),
])
def test_verdict_fails_a_commit_whose_job_was_cancelled_skipped_or_has_no_conclusion(scratch, scope, checks):
    jobs = _jobs((f"app-ci {SHA_A} / scope", scope), (f"app-ci {SHA_A} / app-checks", checks))
    done, out, posted = _verdict(scratch, jobs, shas=(SHA_A,))
    assert done.returncode == 0, done.stderr
    assert out["passed"] == ""
    assert len(posted) == 1 and "state=failure" in posted[0]


def _reads(scratch):
    return int((scratch[3] / "jobs-reads").read_text())


@pytest.mark.parametrize("scope,checks", [("success", ""), ("", "success")])
def test_verdict_reads_the_jobs_ten_times_while_a_conclusion_is_missing(scratch, scope, checks):
    jobs = _jobs((f"app-ci {SHA_A} / scope", scope), (f"app-ci {SHA_A} / app-checks", checks))
    _verdict(scratch, jobs, shas=(SHA_A,))
    assert _reads(scratch) == 10


def test_verdict_reads_the_jobs_once_when_every_conclusion_is_there(scratch):
    jobs = _jobs((f"app-ci {SHA_A} / scope", "success"), (f"app-ci {SHA_A} / app-checks", "failure"))
    _verdict(scratch, jobs, shas=(SHA_A,))
    assert _reads(scratch) == 1


def test_verdict_passes_a_commit_whose_conclusion_shows_on_a_later_read(scratch):
    first = _jobs((f"app-ci {SHA_A} / scope", "success"), (f"app-ci {SHA_A} / app-checks", "success"),
                  (f"app-ci {SHA_B} / scope", "success"), (f"app-ci {SHA_B} / app-checks", ""))
    later = _jobs((f"app-ci {SHA_A} / scope", "success"), (f"app-ci {SHA_A} / app-checks", "success"),
                  (f"app-ci {SHA_B} / scope", "success"), (f"app-ci {SHA_B} / app-checks", "success"))
    done, out, posted = _verdict(scratch, first, shas=(SHA_A, SHA_B), JOBS_LATER=later)
    assert done.returncode == 0, done.stderr
    assert out["passed"] == f"{SHA_A} {SHA_B}"
    assert len(posted) == 2 and all("state=success" in p for p in posted)
    assert _reads(scratch) == 2


def test_verdict_fails_a_commit_with_a_missing_job_and_names_it(scratch):
    jobs = _jobs((f"app-ci {SHA_A} / app-checks", "success"))
    done, out, posted = _verdict(scratch, jobs, shas=(SHA_A,))
    assert out["passed"] == ""
    assert "description=app-ci failed: scope" in posted[0]
    assert _reads(scratch) == 10


# reused results

URL_A = "https://github.com/o/r/actions/runs/11"
URL_B = "https://github.com/o/r/actions/runs/12"


def test_split_passes_every_commit_to_the_checks(scratch):
    run, *_ = scratch
    commits = f"[{_entry(SHA_A, SHA_C)},{_entry(SHA_B, SHA_A)}]"
    done, out = run(_step("app-main.yml", "list", "The commits to check")["run"], COMMITS=commits,
                    SHAS=f"{SHA_A} {SHA_B}")
    assert done.returncode == 0, done.stderr
    assert out["commits"] == commits
    assert out["shas"] == f"{SHA_A} {SHA_B}"
    assert out["all"] == f"{SHA_A} {SHA_B}"


def test_verdict_posts_a_reused_success_naming_its_run_and_checks_the_rest(scratch):
    jobs = _jobs((f"app-ci {SHA_B} / scope", "success"), (f"app-ci {SHA_B} / app-checks", "success"))
    done, out, posted = _verdict(scratch, jobs, shas=(SHA_B,), ALL=f"{SHA_A} {SHA_B}",
                                 REUSED=f"{SHA_A} success {URL_A}")
    assert done.returncode == 0, done.stderr
    assert out["passed"] == f"{SHA_A} {SHA_B}"
    assert len(posted) == 2
    assert f"statuses/{SHA_A}" in posted[0] and "state=success" in posted[0] and "context=app-ci" in posted[0]
    assert f"description=app-ci passed: the same change as {URL_A}" in posted[0]
    assert f"target_url={URL_A}" in posted[0]
    assert f"target_url={RUN}" in posted[1]


def test_verdict_reads_no_jobs_when_every_commit_is_reused(scratch):
    done, out, posted = _verdict(scratch, "", shas=(), ALL=f"{SHA_A} {SHA_B}",
                                 REUSED=f"{SHA_A} success {URL_A}\n{SHA_B} success {URL_B}")
    assert done.returncode == 0, done.stderr
    assert not (scratch[3] / "jobs-reads").exists()
    assert out["passed"] == f"{SHA_A} {SHA_B}"
    assert [f"target_url={u}" in p for u, p in zip((URL_A, URL_B), posted)] == [True, True]


def test_verdict_posts_a_reused_failure_and_passes_nothing_to_the_bench(scratch):
    done, out, posted = _verdict(scratch, "", shas=(), ALL=SHA_A, REUSED=f"{SHA_A} failure {URL_A}")
    assert done.returncode == 0, done.stderr
    assert out["passed"] == ""
    assert len(posted) == 1 and "state=failure" in posted[0]
    assert f"description=app-ci failed: the same change as {URL_A}" in posted[0]


def test_verdict_runs_for_reused_commits_alone_and_the_lookup_job_reads_runs():
    jobs = _app_main()["jobs"]
    assert jobs["verdict"]["if"] == ("always() && needs.list.result == 'success' "
                                     "&& (needs.list.outputs.shas != '' || needs.list.outputs.reused != '')")
    assert jobs["list"]["permissions"] == {"contents": "read", "actions": "read"}
    assert jobs["checks"]["if"] == "needs.list.outputs.commits != '[]'"


# shape

def _app_main():
    return _doc("app-main.yml")


FORWARDED = {
    "catalog": "${{ format('{0}', inputs.catalog) != 'false' }}",
    "tools-ref": "${{ inputs.tools-ref || 'main' }}",
    "own-images": "${{ inputs.own-images }}",
    "runner": "${{ inputs.runner || 'ubuntu-26.04' }}",
}


def test_checks_is_a_matrix_of_calls_that_do_not_cancel_each_other():
    checks = _app_main()["jobs"]["checks"]
    assert checks["strategy"]["fail-fast"] is False
    assert checks["uses"] == "catenahq/catena-templates/.github/workflows/app-ci.yml@main"
    assert checks["with"] == {**FORWARDED, "sha": "${{ matrix.commit.check }}",
                              "base": "${{ matrix.commit.parent }}", "apps": "${{ matrix.commit.apps }}"}
    assert checks["permissions"] == {"actions": "read", "contents": "read", "statuses": "read"}
    assert checks["name"] == "app-ci ${{ matrix.commit.sha }}"


def test_dispatch_passes_the_passed_commits_and_explicit_secrets():
    dispatch = _app_main()["jobs"]["dispatch"]
    assert dispatch["uses"] == "catenahq/catena-templates/.github/workflows/app-dispatch.yml@main"
    forwarded = {k: v for k, v in FORWARDED.items() if k != "own-images"}
    assert dispatch["with"] == {**forwarded, "commits": "${{ needs.verdict.outputs.passed }}"}
    assert set(_doc("app-dispatch.yml")[True]["workflow_call"]["inputs"]) == {"catalog", "tools-ref", "runner",
                                                                              "commits"}
    assert set(_doc("app-tag.yml")[True]["workflow_call"]["inputs"]) == {"catalog", "tools-ref", "main-gate",
                                                                         "runner"}
    assert set(dispatch["secrets"]) == {"RENOVATE_APP_CLIENT_ID", "RENOVATE_APP_PRIVATE_KEY"}
    assert dispatch["secrets"] != "inherit"
    assert dispatch["permissions"] == {"contents": "read"}


def test_app_main_runs_on_a_push_to_main_with_least_permissions_and_no_concurrency_group():
    doc = _app_main()
    assert doc[True]["push"] == {"branches": ["main"]}
    assert doc[True]["workflow_dispatch"] == {"inputs": {"apps": {
        "description": "comma-separated app ids whose last change on main is judged again",
        "type": "string", "required": True}}}
    call = doc[True]["workflow_call"]
    assert set(call["inputs"]) == {"catalog", "tools-ref", "own-images", "runner"}
    assert set(call["secrets"]) == {"RENOVATE_APP_CLIENT_ID", "RENOVATE_APP_PRIVATE_KEY"}
    assert doc["permissions"] == {"contents": "read"}
    assert "concurrency" not in doc
    assert doc["jobs"]["verdict"]["permissions"] == {"actions": "read", "statuses": "write"}


@pytest.mark.parametrize("name", ["app-main.yml", "app-ci.yml", "app-dispatch.yml", "app-tag.yml"])
def test_no_expression_reaches_a_run_script_and_no_secrets_are_inherited(name):
    text = (WORKFLOWS / name).read_text()
    for job in _doc(name)["jobs"].values():
        assert job.get("secrets") != "inherit"
        for step in job.get("steps", []):
            assert "${{" not in step.get("run", ""), step.get("name")
    assert "secrets: inherit" not in text
    assert "origin/main" not in text


def test_app_ci_groups_runs_by_the_checked_commit_and_checks_it_out():
    doc = _doc("app-ci.yml")
    assert "inputs.sha || github.ref" in doc["concurrency"]["group"]
    assert doc[True]["workflow_call"]["inputs"]["sha"]["default"] == ""
    assert doc[True]["workflow_call"]["inputs"]["base"]["default"] == ""
    for job in ("repo", "scope", "plan", "app"):
        checkout = doc["jobs"][job]["steps"][0]
        assert checkout["with"]["ref"] == "${{ inputs.sha }}", job
    # A pull request's base is its merge commit's first parent, never the event's base.sha.
    assert "pull_request.base" not in (WORKFLOWS / "app-ci.yml").read_text()
    for job, step in (("scope", "The change"), ("plan", "Apps the change"), ("app", "scanctl on the app")):
        found = _step("app-ci.yml", job, step)
        assert found["env"]["BASE_SHA"] == "${{ inputs.base }}"
        assert '${BASE_SHA:-$(git rev-parse HEAD^1)}' in found["run"]
    base = _step("app-ci.yml", "repo", "The commit the change is judged from")
    assert base["env"]["BASE_SHA"] == "${{ inputs.base }}" and '${BASE_SHA:-$(git rev-parse HEAD^1)}' in base["run"]
    assert doc["jobs"]["repo"]["steps"][0]["with"]["fetch-depth"] == 2
    nfo = [s for s in doc["jobs"]["repo"]["steps"] if "new-failures-only" in s.get("uses", "")]
    # The catalog's unit tests, the other lints and the render drift run in the checks of .github/checks.yml only.
    assert [s["if"] for s in nfo] == ["env.TEMPLATES_ROOT == ''", "env.TEMPLATES_ROOT != ''"]
    assert all(s["with"]["base"] == "${{ steps.base.outputs.sha }}" for s in nfo)
    for s in nfo:
        assert "make" not in s["with"]["run"] and "git diff" not in s["with"]["run"]
        assert "catena-applint" in s["with"]["run"] and "uv run" not in s["with"]["run"]
    assert "--catalog --nodes 2 /work/blueprints" in nfo[0]["with"]["run"]
    assert "--catalog" not in nfo[1]["with"]["run"]
    loader = _step("app-ci.yml", "repo", "Swarm loader reads each stack file")
    assert "if" not in loader
    assert "blueprints/*/docker-compose.yml" in loader["run"]
    assert "docker stack config --skip-interpolation" in loader["run"]
    assert not any("docker stack config" in s.get("run", "") for s in doc["jobs"]["app"]["steps"])


def test_app_dispatch_leaves_main_to_app_main_and_takes_the_commits():
    doc = _doc("app-dispatch.yml")
    assert doc[True]["push"] == {"branches-ignore": ["main"]}
    assert doc[True]["workflow_call"]["inputs"]["commits"]["default"] == ""
    assert _step("app-dispatch.yml", "dispatch", "The apps the push")["env"]["COMMITS"] == "${{ inputs.commits }}"


def test_app_dispatch_sends_a_branch_s_pushes_one_at_a_time_and_each_send_of_main_on_its_own():
    conc = _doc("app-dispatch.yml")["jobs"]["dispatch"]["concurrency"]
    assert conc["cancel-in-progress"] is True
    assert " ".join(conc["group"].split()) == (
        "app-dispatch:${{ github.repository }}:${{ github.ref_name == github.event.repository.default_branch "
        "&& format(':{0}', github.run_id) || github.ref_name }}")


def test_app_dispatch_runs_the_tools_of_the_default_branch_over_the_pushed_tree():
    doc = _doc("app-dispatch.yml")
    assert doc["env"] == {"TEMPLATES_ROOT": "${{ github.workspace }}", "TOOLS": ".tools", "UV_NO_CONFIG": "1"}
    steps = doc["jobs"]["dispatch"]["steps"]
    tools = next(i for i, s in enumerate(steps) if s.get("name") == "Check out the tools")
    assert "if" not in steps[tools]
    checkout = steps[tools]["with"]
    assert checkout["repository"] == "catenahq/catena-templates" and checkout["path"] == ".tools"
    assert " ".join(checkout["ref"].split()) == (
        "${{ format('{0}', inputs.catalog) == 'false' && inputs.tools-ref "
        "|| github.event.repository.default_branch }}")
    uv = next(i for i, s in enumerate(steps) if "setup-uv" in s.get("uses", ""))
    assert tools < uv and steps[uv]["with"] == {"working-directory": ".tools"}
    calls = [line for s in steps for line in s.get("run", "").splitlines() if "uv run" in line]
    assert calls and all('uv run "$TOOLS/build/' in line for line in calls)


# the image scan

def _scan(scratch, base):
    run, _, _, runner = scratch
    gopath = runner.parent / "go"
    (gopath / "bin").mkdir(parents=True, exist_ok=True)
    scanctl = gopath / "bin" / "scanctl"
    scanctl.write_text('#!/bin/bash\nprintf "%s\\n" "$*" > "$RUNNER_TEMP/args.txt"\n'
                       'printf "%s" "${GITHUB_ACTIONS-unset}" > "$RUNNER_TEMP/actions.txt"\n')
    scanctl.chmod(0o755)
    go = runner.parent / "bin" / "go"
    go.write_text('#!/bin/bash\n[ "$1 $2" = "env GOPATH" ] && echo "' + str(gopath) + '"\n'
                  '[ "$1" = install ] && echo "$2" > "$RUNNER_TEMP/install.txt"\nexit 0\n')
    go.chmod(0o755)
    step = _step("app-ci.yml", "app", "scanctl on the app")
    done, _ = run(step["run"], APP="web", BASE_SHA=base, GITHUB_ACTIONS="true")
    assert done.returncode == 0, done.stderr
    return ((runner / "args.txt").read_text(), (runner / "actions.txt").read_text(),
            (runner / "scanctl-app.yml").read_text())


def test_the_image_scan_installs_scanctl_at_the_commit_of_the_lock(scratch):
    _scan(scratch, "b" * 40)
    lock = (ROOT / ".github" / "catenahq.lock").read_text().splitlines()
    sha = next(line.split()[1] for line in lock if line.startswith("catenahq/scanctl "))
    install = (scratch[3] / "install.txt").read_text().strip()
    assert install == f"github.com/catenahq/scanctl/cmd/scanctl@{sha}"
    assert re.fullmatch(r"[0-9a-f]{40}", sha) and "@latest" not in install


def test_the_image_scan_fails_when_the_lock_has_no_scanctl_line(scratch, tmp_path):
    run = scratch[0]
    (tmp_path / "tools" / ".github").mkdir(parents=True)
    (tmp_path / "tools" / ".github" / "catenahq.lock").write_text("catenahq/contracts abc # main\n")
    step = _step("app-ci.yml", "app", "scanctl on the app")
    done, _ = run(step["run"], APP="web", BASE_SHA="b" * 40, TOOLS=str(tmp_path / "tools"))
    assert done.returncode != 0 and "no catenahq/scanctl line" in done.stdout


def test_the_image_scan_is_judged_from_the_changes_base_over_the_apps_compose(scratch):
    args, actions, config = _scan(scratch, "b" * 40)
    assert f"-baseline-ref {'b' * 40}" in args
    assert "-config" in args and "-summary" in args
    assert "file: blueprints/web/docker-compose.yml" in config
    assert actions == "true"


# own images in the provenance step

def _provenance(scratch, folders, templates_root, caller=""):
    run, _, _, runner = scratch
    (runner.parent / "repo" / "images").mkdir(exist_ok=True)
    for folder in folders:
        (runner.parent / "repo" / "images" / folder).mkdir(exist_ok=True)
    (runner.parent / "repo" / "images" / "README.md").write_text("x")
    uv = runner.parent / "bin" / "uv"
    uv.write_text('#!/bin/bash\nprintf "%s" "$PROVENANCE_OWN_IMAGES" > "$RUNNER_TEMP/own.txt"\n')
    uv.chmod(0o755)
    step = _step("app-ci.yml", "app", "Provenance")
    done, _ = run(step["run"], APP="web", OWNER="CatenaHQ", CALLER_OWN_IMAGES=caller,
                  TEMPLATES_ROOT=templates_root)
    assert done.returncode == 0, done.stderr
    return (runner / "own.txt").read_text()


def test_the_catalog_lists_an_own_image_for_each_folder_of_images(scratch):
    assert _provenance(scratch, ["erpnext-helpdesk", "other"], "") == (
        "ghcr.io/catenahq/erpnext-helpdesk,ghcr.io/catenahq/other")


def test_the_callers_own_images_join_the_catalogs(scratch):
    assert _provenance(scratch, ["erpnext-helpdesk"], "", caller="ghcr.io/x/y") == (
        "ghcr.io/x/y,ghcr.io/catenahq/erpnext-helpdesk")


def test_another_repository_keeps_only_its_own_images_list(scratch, tmp_path):
    assert _provenance(scratch, ["erpnext-helpdesk"], str(tmp_path), caller="ghcr.io/x/y") == "ghcr.io/x/y"
    assert _provenance(scratch, [], str(tmp_path)) == ""


def test_a_catalog_without_images_adds_nothing(scratch):
    assert _provenance(scratch, [], "") == ""


def test_app_ci_holds_no_contracts_clone():
    # tests/test_monitoring_apps.py and tests/test_quiesce_lint.py read ../contracts/default-apps/wiring.json;
    # only the python check of .github/checks.yml runs them, so app-ci's repo job holds no clone.
    assert not [s for s in _doc("app-ci.yml")["jobs"]["repo"]["steps"] if "git clone" in s.get("run", "")]


def test_the_age_is_asked_of_a_pull_request_from_a_fork_only():
    env = _step("app-ci.yml", "app", "Provenance")["env"]
    assert env["PROVENANCE_CHECK_AGE"] == (
        "${{ github.event_name == 'pull_request' && "
        "github.event.pull_request.head.repo.full_name != github.repository }}")


# scope of a merge commit

def _merge_scene(scratch):
    """main holds `root`; a side branch changes two apps; main merges it. Returns (merge, first parent)."""
    _, git, commit, _ = scratch
    commit("README.md")
    git("checkout", "-q", "-b", "side")
    commit("blueprints/x/docker-compose.yml")
    commit("blueprints/z/docker-compose.yml")
    git("checkout", "-q", "main")
    first = commit("notes.txt")
    git("merge", "--no-ff", "-qm", "merge side", "side")
    return git("rev-parse", "HEAD"), first


def _scope(scratch, base, checked):
    run, *_ = scratch
    return run(_step("app-ci.yml", "scope", "The change")["run"], BASE_SHA=base, CHECKED_SHA=checked, APPS="")[0]


@needs_uv
def test_a_merge_commit_passes_scope_on_the_push_path_with_a_log_line(scratch):
    merge, first = _merge_scene(scratch)
    done = _scope(scratch, first, merge)
    assert done.returncode == 0, done.stderr
    assert "its sides are checked on their own" in done.stdout


@needs_uv
def test_the_pull_request_path_judges_a_merge_commit_as_before(scratch):
    merge, first = _merge_scene(scratch)
    done = _scope(scratch, first, "")
    assert done.returncode == 1
    assert "touches 2 apps" in done.stderr


@needs_uv
def test_a_pull_request_is_judged_from_its_merge_commit_s_first_parent(scratch):
    # main changed app y after the branch left it; the event's base.sha would still name that point.
    _, git, commit, _ = scratch
    point = commit("README.md")
    git("checkout", "-q", "-b", "pr")
    commit("blueprints/x/docker-compose.yml")
    git("checkout", "-q", "main")
    commit("blueprints/y/docker-compose.yml")
    git("merge", "--no-ff", "-qm", "the merge ref of pr", "pr")
    assert _scope(scratch, "", "").returncode == 0
    done = _scope(scratch, point, "")
    assert done.returncode == 1 and "touches 2 apps" in done.stderr


@needs_uv
def test_a_single_parent_commit_of_two_apps_still_fails_scope_on_the_push_path(scratch):
    _, git, commit, _ = scratch
    commit("README.md")
    base = git("rev-parse", "HEAD")
    head = commit("blueprints/x/docker-compose.yml", "blueprints/z/docker-compose.yml")
    assert _scope(scratch, base, head).returncode == 1


# app-ci with named apps

def test_app_ci_groups_a_re_judge_by_its_apps_too():
    group = _doc("app-ci.yml")["concurrency"]["group"]
    assert "inputs.sha || github.ref" in group and "inputs.apps" in group
    assert _doc("app-ci.yml")[True]["workflow_call"]["inputs"]["apps"]["default"] == ""


def _plan(scratch, apps):
    run, _, _, runner = scratch
    if shutil.which("jq") is None:
        # The step's only jq use: non-empty lines to a compact JSON list.
        jq = runner.parent / "bin" / "jq"
        jq.write_text('#!/usr/bin/env python3\nimport json, sys\n'
                      'print(json.dumps([l for l in sys.stdin.read().split("\\n") if l], separators=(",", ":")))\n')
        jq.chmod(0o755)
    return run(_step("app-ci.yml", "plan", "Apps the change")["run"], APPS=apps, BASE_SHA="")


@needs_uv
def test_the_plan_lists_the_named_apps_main_still_has(scratch):
    _, _, commit, _ = scratch
    commit("README.md", *_app_files("web"))
    done, out = _plan(scratch, "web,ghost")
    assert done.returncode == 0, done.stderr
    assert out["apps"] == '["web"]'


@needs_uv
def test_the_plan_refuses_apps_that_are_not_plain_slugs(scratch):
    _, _, commit, _ = scratch
    commit("README.md")
    done, out = _plan(scratch, "web,$(ls)")
    assert done.returncode == 1
    assert "apps" not in out


@needs_uv
def test_the_plan_reads_the_diff_when_no_apps_are_named(scratch):
    _, _, commit, _ = scratch
    commit("README.md")
    commit(*_app_files("web"))
    done, out = _plan(scratch, "")
    assert done.returncode == 0, done.stderr
    assert out["apps"] == '["web"]'


def test_scope_passes_with_named_apps_whatever_the_diff_holds(scratch):
    run, _, commit, _ = scratch
    commit("README.md")
    commit(*_app_files("web"), *_app_files("api"))
    done, _ = run(_step("app-ci.yml", "scope", "The change")["run"], APPS="web", BASE_SHA="", CHECKED_SHA="")
    assert done.returncode == 0, done.stderr
    assert "checked that the last change" in done.stdout


# the gate on a tag

GATE = _step("app-tag.yml", "tag", "Hold back")


@contextmanager
def _statuses_api(body, code=200):
    """A local GitHub API that answers every request with `body`; yields its address
    and the list of paths it receives."""
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", paths
    finally:
        server.shutdown()
        server.server_close()


def _gate(scratch, plan, status, sha=None, code=200):
    run, git, commit, runner = scratch
    (runner / "plan.txt").write_text(plan)
    with _statuses_api(status, code) as (api, _):
        done, _ = run(GATE["run"], SHA=sha or git("rev-parse", "HEAD"), GITHUB_API_URL=api)
    assert done.returncode == 0, done.stderr
    return done, (runner / "plan.txt").read_text()


def _app_commit(scratch):
    _, git, commit, _ = scratch
    commit("README.md")
    last = commit("blueprints/web/docker-compose.yml")
    commit("notes.txt")
    return last


def _status(state="success", creator="github-actions[bot]", url=RUN, context="app-ci"):
    return json.dumps([{"context": context, "state": state, "creator": {"login": creator}, "target_url": url}])


@needs_uv
@pytest.mark.parametrize("action", ["create web/1.0-1", "mark web/1.0-1"])
def test_an_app_whose_last_change_passed_app_ci_keeps_its_line(scratch, action):
    _app_commit(scratch)
    done, plan = _gate(scratch, f"web {action}\n", _status())
    assert plan == f"web {action}\n"
    assert "::warning::" not in done.stdout


@needs_uv
@pytest.mark.parametrize("status", [
    _status(state="failure"),
    _status(state="pending"),
    "[]",
    _status(context="app-tests"),
    json.dumps([{"context": "app-ci", "state": "failure", "creator": {"login": "github-actions[bot]"},
                 "target_url": RUN},
                {"context": "app-ci", "state": "success", "creator": {"login": "github-actions[bot]"},
                 "target_url": RUN}]),
    _status(creator="someone"),
    _status(creator="catenahq-renovate[bot]"),
    _status(url="https://github.com/other/r/actions/runs/5"),
    _status(url="https://example.com/o/r/actions/runs/5"),
    _status(url="https://github.com/o/r/actions/runs/5/x"),
    _status(url=""),
])
def test_an_app_whose_last_change_has_no_app_ci_success_is_dropped_with_a_warning(scratch, status):
    last = _app_commit(scratch)
    done, plan = _gate(scratch, "web create web/1.0-1\n", status)
    assert plan == ""
    assert f"::warning::web: {last}" in done.stdout


@needs_uv
def test_an_unreadable_status_holds_the_app_back(scratch):
    last = _app_commit(scratch)
    done, plan = _gate(scratch, "web create web/1.0-1\n", "{}", code=500)
    assert plan == ""
    assert f"::warning::web: {last}" in done.stdout


@needs_uv
def test_an_app_with_no_commit_is_dropped(scratch):
    _app_commit(scratch)
    done, plan = _gate(scratch, "ghost create ghost/1.0-1\n", _status())
    assert plan == ""
    assert "::warning::ghost: no commit" in done.stdout


@needs_uv
def test_a_skip_line_passes_through_and_only_the_held_line_is_dropped(scratch):
    _app_commit(scratch)
    plan_in = "web skip web/1.0-1\nghost create ghost/1.0-1\n"
    _, plan = _gate(scratch, plan_in, _status())
    assert plan == "web skip web/1.0-1\n"


def test_the_gate_is_skipped_for_another_repository_and_reads_statuses_with_the_mint():
    assert GATE["if"] == ("format('{0}', inputs.catalog) != 'false' || "
                          "format('{0}', inputs.main-gate) == 'true'")
    mint = _step("app-tag.yml", "tag", "Mint a GitHub App token")
    assert mint["with"]["permission-statuses"] == "read"
    names = [s.get("name", "") for s in _doc("app-tag.yml")["jobs"]["tag"]["steps"]]
    assert names.index(GATE["name"]) == names.index("Write the tags") - 1


@needs_uv
def test_the_gate_keeps_the_from_of_a_presentation_line(scratch):
    _app_commit(scratch)
    _, plan = _gate(scratch, "web create web/1.0-2 web/1.0-1\nx skip x/1.0-1\n", _status())
    assert plan == "web create web/1.0-2 web/1.0-1\nx skip x/1.0-1\n"


@needs_uv
def test_the_gate_does_not_read_the_from_into_the_tag(scratch):
    _app_commit(scratch)
    done, plan = _gate(scratch, "web create web/1.0-2 web/1.0-1\n", _status(state="failure"))
    assert plan == ""
    assert "web/1.0-2 is not written" in done.stdout


# the annotation

WRITE = _step("app-tag.yml", "tag", "Write the tags")


def _write(scratch, plan):
    run, git, _, runner = scratch
    (runner / "plan.txt").write_text(plan)
    sha = git("rev-parse", "HEAD")
    done, _ = run(WRITE["run"], SHA=sha, RUN=RUN)
    assert done.returncode == 0, done.stderr
    posted = runner / "posted.txt"
    return sha, (posted.read_text() if posted.exists() else "")


def test_a_create_line_with_a_from_says_the_runtime_and_tests_are_the_froms(scratch):
    _, _, commit, _ = scratch
    commit("README.md")
    sha, posted = _write(scratch, "web create web/1.0-2 web/1.0-1\n")
    assert (f"tag=web/1.0-2 -f message=app-tests passed at {sha}: {RUN}\n\n"
            "Runtime and tests as web/1.0-1; this revision changes the presentation alone.") in posted


def test_a_create_line_without_a_from_has_the_one_line_annotation(scratch):
    _, _, commit, _ = scratch
    commit("README.md")
    sha, posted = _write(scratch, "web create web/1.0-2\n")
    assert f"message=app-tests passed at {sha}: {RUN} -f object={sha}" in posted
    assert "Runtime and tests as" not in posted


def test_a_skip_line_with_a_tag_and_no_from_writes_nothing(scratch):
    _, _, commit, _ = scratch
    commit("README.md")
    assert _write(scratch, "web skip web/1.0-1\n")[1] == ""


# the run that passed

VALIDATE = _step("app-tag.yml", "tag", "Validate the payload")


def test_a_pass_of_a_run_of_this_repository_is_taken(scratch):
    run, *_ = scratch
    done, _ = run(VALIDATE["run"], SHA="a" * 40, APPS="web", RUN=RUN)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("url", [
    "https://github.com/o/ops/actions/runs/5",
    "https://github.com/other/r/actions/runs/5",
    "https://github.com/o/r/actions/runs/5/x",
    "",
])
def test_a_pass_of_any_other_run_is_refused(scratch, url):
    run, *_ = scratch
    done, _ = run(VALIDATE["run"], SHA="a" * 40, APPS="web", RUN=url)
    assert done.returncode == 1
    assert "run is not the address of a run of this repository" in done.stdout


def test_the_sizing_reads_the_artifact_of_this_repository_s_run():
    mint = _step("app-tag.yml", "tag", "Mint a token that reads the app-tests run")
    assert mint["with"]["repositories"] == "${{ github.event.repository.name }}"
    assert mint["with"]["permission-actions"] == "read"
    assert _doc("app-tag.yml")["jobs"]["tag"]["env"]["REPO"] == "${{ github.repository }}"
    sizing = _step("app-tag.yml", "tag", "Open or update the sizing pull request")
    assert 'gh run download "$run_id" --repo "$REPO" -n "app-tests-$app"' in sizing["run"]
