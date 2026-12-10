"""Unit tests for lib/versions.py: version, revision, tag order, the
one-app scope check, the tested state and the same-change test."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import pack, versions  # noqa: E402


@pytest.mark.parametrize("ref,version", [
    ("nextcloud:31.0.8-apache", "31.0.8"),
    ("outlinewiki/outline:1.10.1", "1.10.1"),
    ("redis:v7.4.11-alpine", "7.4.11"),
    ("ghcr.io/nextcloud-releases/aio-talk:20261014_095932", "20261014_095932"),
    ("app:2.1@sha256:abc", "2.1"),
    ("${APP_IMAGE:-ghcr.io/example/app:3.0.0}", "3.0.0"),
])
def test_the_version_is_the_number_the_image_tag_opens_with(ref, version):
    assert versions.version_of_image(ref) == version


@pytest.mark.parametrize("ref", ["nextcloud", "app:latest", "app:stable-alpine", "app@sha256:abc"])
def test_an_image_without_a_numeric_tag_has_no_version(ref):
    with pytest.raises(versions.VersionError):
        versions.version_of_image(ref)


def _compose(block=None, routed="app"):
    """A compose whose service `routed` carries the main address's labels."""
    doc = {"services": {
        "app": {"image": "nextcloud:31.0.8-apache"},
        "db": {"image": "postgres:18.6-alpine"},
    }}
    doc["services"].setdefault(routed, {})["labels"] = ["vps.route.host=x", "vps.route.port=80"]
    if block:
        doc["x-catena"] = block
    return doc


def test_the_version_comes_from_the_main_address_service():
    assert versions.app_version(_compose(routed="app")) == "31.0.8"
    assert versions.app_version(_compose(routed="db")) == "18.6"


def test_version_from_names_the_service_when_the_block_has_one():
    assert versions.app_version(_compose({"version_from": "db"})) == "18.6"


def test_a_service_without_an_image_has_no_version():
    with pytest.raises(versions.VersionError):
        versions.app_version(_compose(routed="worker"))


def test_the_revision_is_one_plus_the_highest_revision_at_that_version():
    tags = [
        "nextcloud/31.0.7-1",
        "nextcloud/31.0.8-1",
        "nextcloud/31.0.8-2",
        "other/31.0.8-1",
        "nextcloud/31.0.80-1",
        "nextcloud/not-a-version",
    ]
    assert versions.next_revision("nextcloud", "31.0.8", tags) == 3
    assert versions.next_revision("nextcloud", "31.0.9", tags) == 1
    assert versions.next_revision("nextcloud", "31.0.8", []) == 1
    assert versions.tag_name("nextcloud", "31.0.8", 3) == "nextcloud/31.0.8-3"
    # A deleted lower revision leaves a gap: the next tag follows the highest one.
    assert versions.next_revision("nextcloud", "34.0.5", ["nextcloud/34.0.5-2"]) == 3


def test_tags_order_by_version_then_revision_not_as_text():
    tags = [
        "app/1.10.0-1",
        "app/1.9.0-2",
        "app/1.9.0-10",
        "app/1.9.0-1",
        "app/2.0.0-1",
        "other/9.9.9-1",
        "app/junk",
    ]
    assert versions.sort_tags("app", tags) == [
        "app/1.9.0-1", "app/1.9.0-2", "app/1.9.0-10", "app/1.10.0-1", "app/2.0.0-1"]


def test_an_app_is_one_app_across_its_folder_files():
    assert versions.scope_errors([
        "blueprints/outline/docker-compose.yml",
        "blueprints/outline/logo.png",
        "blueprints/outline/app.json",
    ]) == []


def test_a_change_to_two_apps_fails_the_scope_check():
    errors = versions.scope_errors(["blueprints/outline/docker-compose.yml", "blueprints/kimai/app.json"])
    assert errors == ["the change touches 2 apps (kimai, outline); "
                      "a commit or pull request changes one app"]


def test_a_change_to_no_app_passes_the_scope_check():
    assert versions.scope_errors(["lib/model.py", "catalog-meta.json"]) == []


def test_the_one_app_hook_lists_both_sides_of_a_file_moved_between_apps(tmp_path):
    entry = next(h["entry"] for r in __import__("yaml").safe_load(
        (ROOT / ".pre-commit-config.yaml").read_text())["repos"] for h in r["hooks"] if h["id"] == "one-app")
    diff = entry.split("'")[1].split("|")[0].strip()
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, env=env, check=True,
                              capture_output=True, text=True).stdout

    git("init", "-q")
    for app in ("a", "b"):
        (tmp_path / "blueprints" / app).mkdir(parents=True)
    body = "".join(f"line {i}\n" for i in range(20))
    (tmp_path / "blueprints/a/moved.txt").write_text(body)
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "seed")
    git("mv", "blueprints/a/moved.txt", "blueprints/b/moved.txt")
    paths = git(*diff.split()[1:]).split()
    assert sorted(paths) == ["blueprints/a/moved.txt", "blueprints/b/moved.txt"]
    assert versions.scope_errors(paths)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A catalog checkout holding the app `web` at image web:1.2.0, as versions reads it."""
    for key, value in (("GIT_CONFIG_GLOBAL", "/dev/null"), ("GIT_CONFIG_NOSYSTEM", "1"),
                       ("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.test"),
                       ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.test")):
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(versions, "ROOT", tmp_path)

    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    def commit(image):
        (tmp_path / "blueprints" / "web").mkdir(parents=True, exist_ok=True)
        (tmp_path / "blueprints" / "web" / "docker-compose.yml").write_text(
            f"services:\n  web:\n    image: {image}\n    labels:\n      - vps.route.host=x\n")
        (tmp_path / "blueprints" / "web" / "app.json").write_text(_card({"upstream_url": "https://fixture.test"}))
        git("add", "-A")
        git("commit", "-qm", image)

    git("init", "-q")
    commit("web:1.2.0")
    return git, commit


def test_an_app_without_a_tag_is_untested_and_a_pass_creates_its_first(repo):
    assert versions.tested_state("web") == (versions.UNTESTED, None)
    assert versions.plan("web") == "create web/1.2.0-1"


def test_a_pass_marks_the_hand_made_tag_that_holds_the_same_files(repo):
    git, _ = repo
    git("tag", "web/1.2.0-1")
    assert versions.tested_state("web") == (versions.UNTESTED, "web/1.2.0-1")
    assert versions.plan("web") == "mark web/1.2.0-1"


def test_an_app_whose_newest_tag_a_pass_made_is_tested(repo):
    git, _ = repo
    git("tag", "web/1.2.0-1")
    git("tag", "-a", "web/1.2.0-2", "-m", f"{versions.PASSED} at abc: https://x")
    assert versions.tested_state("web") == (versions.TESTED, "web/1.2.0-2")
    assert versions.plan("web") == "skip web/1.2.0-2"


def test_an_app_changed_since_its_tag_gets_a_new_one(repo):
    git, commit = repo
    git("tag", "-a", "web/1.2.0-1", "-m", f"{versions.PASSED} at abc: https://x")
    commit("web:1.3.0")
    assert versions.tested_state("web") == (versions.CHANGED, "web/1.2.0-1")
    assert versions.plan("web") == "create web/1.3.0-1"


def test_a_late_pass_of_an_older_commit_leaves_the_newer_tag_the_newest(repo):
    # Hosts take the highest tag: a tag on the older commit would take them back to it.
    git, commit = repo
    older = subprocess.run(["git", "-C", str(versions.ROOT), "rev-parse", "HEAD"],
                           capture_output=True, text=True, check=True).stdout.strip()
    commit("web:1.2.0\n    restart: always")
    git("tag", "-a", "web/1.2.0-1", "-m", f"{versions.PASSED} at def: https://x")
    assert versions.tested_state("web", older) == (versions.CHANGED, "web/1.2.0-1")
    assert versions.plan("web", older) == "skip web/1.2.0-1"


def _head():
    return subprocess.run(["git", "-C", str(versions.ROOT), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()


def _outside_file(git, name):
    """A commit that changes a file outside the app."""
    (versions.ROOT / name).write_text(name)
    git("add", "-A")
    git("commit", "-qm", name)


def test_a_plan_reads_the_passed_commit_not_the_checkout(repo):
    # app-tag.yml runs the default branch's tools over a commit that may predate them.
    git, _ = repo
    older = _head()
    _outside_file(git, "notes.txt")
    assert versions.plan("web", older) == "create web/1.2.0-1"
    assert versions.plan("web") == "create web/1.2.0-1"


def test_a_pass_of_a_commit_whose_app_main_has_since_changed_is_skipped(repo):
    git, commit = repo
    older = _head()
    commit("web:1.3.0")
    assert versions.plan("web", older) == "skip -"
    git("tag", "-a", "web/1.3.0-1", "-m", f"{versions.PASSED} at {'a' * 40}: https://x")
    assert versions.plan("web", older) == "skip web/1.3.0-1"


def test_a_reverted_bump_withdraws_its_tag_and_the_older_tag_is_newest_again(repo, capsys):
    git, commit = repo
    git("tag", "-a", "web/1.2.0-1", "-m", f"{versions.PASSED} at abc: https://x")
    commit("web:1.3.0")
    git("tag", "-a", "web/1.3.0-1", "-m", f"{versions.PASSED} at def: https://x")
    assert versions.withdrawn("web") == []
    commit("web:1.2.0")
    assert versions.withdrawn("web") == ["web/1.3.0-1"]
    assert versions.tested_state("web") == (versions.TESTED, "web/1.2.0-1")
    assert versions.plan("web") == "skip web/1.2.0-1"
    assert versions.main(["withdrawn", "web"]) == 0
    assert capsys.readouterr().out == "web/1.3.0-1\n"


def test_a_downgrade_to_a_version_with_no_tag_withdraws_the_tags_above_it(repo):
    git, commit = repo
    commit("web:1.3.0")
    git("tag", "-a", "web/1.3.0-1", "-m", f"{versions.PASSED} at def: https://x")
    commit("web:1.2.5")
    assert versions.withdrawn("web") == ["web/1.3.0-1"]
    assert versions.plan("web") == "create web/1.2.5-1"


def test_a_reverted_change_at_one_version_withdraws_the_later_revision(repo):
    git, commit = repo
    git("tag", "-a", "web/1.2.0-1", "-m", f"{versions.PASSED} at abc: https://x")
    commit("web:1.2.0\n    restart: always")
    git("tag", "-a", "web/1.2.0-2", "-m", f"{versions.PASSED} at def: https://x")
    commit("web:1.2.0")
    assert versions.withdrawn("web") == ["web/1.2.0-2"]


def test_a_tag_on_a_commit_main_does_not_hold_is_not_withdrawn(repo):
    git, commit = repo
    git("tag", "-a", "web/1.2.0-1", "-m", f"{versions.PASSED} at abc: https://x")
    git("checkout", "-q", "-b", "side")
    commit("web:1.3.0")
    git("tag", "-a", "web/1.3.0-1", "-m", f"{versions.PASSED} at def: https://x")
    git("checkout", "-q", "-")
    assert versions.withdrawn("web") == []


def _squash(repo, main_move, merged_image):
    """(sha, base, cand): a branch holding `web:1.3.0`, and the commit that squashes it onto main."""
    git, commit = repo
    git("branch", "-M", "main")
    git("checkout", "-q", "-b", "br")
    commit("web:1.3.0")
    cand = _head()
    git("checkout", "-q", "main")
    main_move(git, commit)
    base = _head()
    commit(merged_image)
    return _head(), base, cand


def test_a_squash_of_the_same_files_is_the_same_change_whatever_main_did_outside_the_app(repo):
    sha, base, cand = _squash(repo, lambda git, _: _outside_file(git, "notes.txt"), "web:1.3.0")
    assert versions.same_change("web", sha, base, cand)
    assert versions.main(["same", "web", "--ref", sha, "--base", base, "--from", cand]) == 0


def test_a_squash_that_holds_other_app_files_than_the_branch_is_a_different_change(repo):
    sha, base, cand = _squash(repo, lambda git, _: _outside_file(git, "notes.txt"), "web:1.4.0")
    assert not versions.same_change("web", sha, base, cand)
    assert versions.main(["same", "web", "--ref", sha, "--base", base, "--from", cand]) == 1


def test_main_changing_the_app_between_the_two_forks_is_a_different_change(repo):
    sha, base, cand = _squash(repo, lambda _, commit: commit("web:1.1.0"), "web:1.3.0")
    assert not versions.same_change("web", sha, base, cand)


def test_a_commit_is_the_same_change_as_itself(repo):
    _, commit = repo
    base = _head()
    commit("web:1.3.0")
    sha = _head()
    assert versions.same_change("web", sha, base, sha)


def test_a_candidate_absent_from_the_checkout_is_not_the_same_change(repo):
    _, commit = repo
    base = _head()
    commit("web:1.3.0")
    sha = _head()
    assert not versions.same_change("web", sha, base, "0" * 40)
    assert versions.main(["same", "web", "--ref", sha, "--base", base, "--from", "0" * 40]) == 1


def test_same_takes_only_full_lowercase_shas_and_plain_app_ids(repo):
    sha = _head()
    assert versions.main(["same", "web", "--ref", sha, "--base", sha, "--from=--upload-pack=x"]) == 1
    assert versions.main(["same", "web", "--ref", sha, "--base", sha, "--from", sha.upper()]) == 1
    assert versions.main(["same", "../web", "--ref", sha, "--base", sha, "--from", sha]) == 1
    assert versions.main(["same", "web", "--ref", sha, "--base", sha, "--from", sha]) == 0


def test_tested_run_is_the_address_of_the_run_that_made_the_newest_tag(repo, capsys):
    git, _ = repo
    run = "https://github.com/o/ops/actions/runs/7"
    git("tag", "-a", "web/1.2.0-1", "-m", f"{versions.PASSED} at {'a' * 40}: {run}")
    assert versions.tested_run("web") == run
    assert versions.main(["tested-run", "web"]) == 0
    assert capsys.readouterr().out == run + "\n"


def test_tested_run_is_empty_for_a_hand_made_newest_tag(repo, capsys):
    git, _ = repo
    git("tag", "-a", "web/1.2.0-1", "-m", f"{versions.PASSED} at {'a' * 40}: https://x")
    git("tag", "web/1.2.0-2")
    assert versions.tested_run("web") is None
    assert versions.main(["tested-run", "web"]) == 0
    assert capsys.readouterr().out == ""


def test_tested_run_is_empty_for_changed_files(repo):
    git, commit = repo
    git("tag", "-a", "web/1.2.0-1", "-m", f"{versions.PASSED} at {'a' * 40}: https://x")
    commit("web:1.3.0")
    assert versions.tested_run("web") is None


def test_templates_root_points_the_tags_at_another_tree(repo, tmp_path):
    git, _ = repo
    git("tag", "web/1.2.0-1")
    env = {**os.environ, "TEMPLATES_ROOT": str(tmp_path), "PYTHONPATH": str(ROOT)}
    done = subprocess.run([sys.executable, str(ROOT / "build" / "versions.py"), "plan", "web"],
                          cwd=ROOT.parent, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "mark web/1.2.0-1"


def test_last_change_is_the_newest_commit_that_touched_the_app(repo, capsys):
    git, commit = repo
    first = _head()
    _outside_file(git, "notes.txt")
    assert versions.last_change("web", "HEAD") == first
    commit("web:1.3.0")
    second = _head()
    _outside_file(git, "more.txt")
    assert versions.last_change("web") == second
    assert versions.last_change("web", first) == first
    assert versions.main(["last-change", "web", "--ref", "HEAD"]) == 0
    assert capsys.readouterr().out == second + "\n"


def test_last_change_follows_first_parents_so_a_merge_is_the_change(repo):
    git, commit = repo
    git("branch", "-M", "main")
    git("checkout", "-q", "-b", "br")
    commit("web:1.3.0")
    git("checkout", "-q", "main")
    _outside_file(git, "notes.txt")
    git("merge", "--no-ff", "-qm", "merge br", "br")
    assert versions.last_change("web") == _head()


def test_last_change_prints_nothing_for_an_app_no_commit_touched(repo, capsys):
    assert versions.last_change("other") == ""
    assert versions.main(["last-change", "other"]) == 0
    assert capsys.readouterr().out == ""


def test_last_change_refuses_an_id_that_is_not_a_plain_slug(repo, capsys):
    assert versions.main(["last-change", "../web"]) == 1
    assert "not a plain app id" in capsys.readouterr().err


def _ci(state, seen=None):
    run = "https://github.com/o/r/actions/runs/5"

    def fetch(url):
        if seen is not None:
            seen.append(url)
        return [{"context": "app-ci", "state": state, "target_url": run,
                 "creator": {"login": "github-actions[bot]"}}]

    return fetch


def test_an_app_whose_last_main_change_failed_app_ci_is_held(repo):
    git, commit = repo
    git("tag", "-a", "web/1.2.0-1", "-m", f"{versions.PASSED} at abc: https://x")
    commit("web:1.3.0")
    assert versions.tested_state("web") == (versions.CHANGED, "web/1.2.0-1")
    seen = []
    assert versions.held("web", repo="o/r", fetch=_ci("failure", seen))
    assert versions.held("web", repo="o/r", fetch=_ci("error"))
    assert seen[0].startswith("https://api.github.com/repos/o/r/commits/")


def test_an_app_is_not_held_by_a_passed_pending_or_unread_app_ci(repo):
    for state in ("success", "pending"):
        assert not versions.held("web", repo="o/r", fetch=_ci(state))
    assert not versions.held("web", repo="o/r", fetch=lambda url: None)
    assert not versions.held("web", repo="", fetch=_ci("failure"))


def test_tested_ci_names_a_held_app_and_lists_it_first(repo, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(versions.app_checks, "ci_state", lambda sha, slug, fetch=None: "failure")
    assert versions.main(["tested", "--ci"]) == 0
    assert capsys.readouterr().out == "web\theld\t-\n"
    assert versions.main(["tested", "--needs-run", "--ci"]) == 0
    assert capsys.readouterr().out == "web\n"
    assert versions.main(["tested"]) == 0
    assert capsys.readouterr().out == "web\tuntested\t-\n"


def test_tested_lists_the_apps_that_need_a_run(repo, capsys):
    assert versions.main(["tested"]) == 0
    assert capsys.readouterr().out == "web\tuntested\t-\n"
    assert versions.main(["tested", "--needs-run"]) == 0
    assert capsys.readouterr().out == "web\n"


# The scheduled rotation of the app tests.

def test_consecutive_days_take_consecutive_windows_of_the_ring_and_every_app_comes_round():
    known = ["e", "a", "d", "c", "b"]
    day = date(2026, 12, 10)
    first = versions.rotation(known, day, 2)
    nxt = versions.rotation(known, date.fromordinal(day.toordinal() + 1), 2)
    ring = sorted(known)
    assert nxt[0] == ring[(ring.index(first[-1]) + 1) % len(ring)]
    seen = set()
    for i in range(5):
        seen |= set(versions.rotation(known, date.fromordinal(day.toordinal() + i), 2))
    assert seen == set(known)
    assert versions.rotation(known, day, 9) == versions.rotation(known, day, 5)
    assert versions.rotation([], day, 3) == versions.rotation(known, day, 0) == []


def test_a_night_takes_the_apps_that_need_a_run_first_and_fills_the_rest_from_every_app():
    day = date(2026, 12, 10)
    known = [f"app{i}" for i in range(10)]
    got = versions.nightly(known, day, 3, ["app7"])
    assert got[0] == "app7" and len(got) == 3 and len(set(got)) == 3
    assert got[1:] == [a for a in versions.rotation(known, day, 3) if a != "app7"][:2]
    many = ["app1", "app2", "app3", "app4", "app5"]
    assert versions.nightly(known, day, 3, many) == versions.rotation(many, day, 3)
    assert versions.nightly(known, day, 3, ["gone"]) == versions.rotation(known, day, 3)


def test_nightly_prints_the_day_s_apps_as_a_json_array(repo, capsys):
    assert versions.main(["nightly", "--count", "3"]) == 0
    assert json.loads(capsys.readouterr().out) == ["web"]


def test_every_app_in_the_catalog_has_a_readable_version():
    for path in sorted((ROOT / "blueprints").glob("*/app.json")):
        app = path.parent.name
        tag = versions.next_tag(app, [])
        assert versions.parse_tag(app, tag) is not None, tag


def test_scope_command_exit_codes(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("blueprints/a/app.json\nblueprints/b/app.json\n"))
    assert versions.main(["scope"]) == 1
    assert "touches 2 apps" in capsys.readouterr().err
    monkeypatch.setattr(sys, "stdin", io.StringIO("blueprints/a/app.json\n"))
    assert versions.main(["scope"]) == 0


# Classes of a change.

RUNTIME, VERIFICATION, PRESENTATION = versions.RUNTIME, versions.VERIFICATION, versions.PRESENTATION
COMPOSE = "blueprints/web/docker-compose.yml"
CARD = "blueprints/web/app.json"


def _put(git, files=None, remove=()):
    """A commit that writes `files` (path -> text) and deletes `remove`; its id."""
    for path, text in (files or {}).items():
        target = versions.ROOT / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    for path in remove:
        (versions.ROOT / path).unlink()
    git("add", "-A")
    git("commit", "-qm", "change")
    return _head()


def _card(fields=None):
    """A card file's text: the fields of `fields` over a small valid card."""
    return json.dumps({"schema": 1, "en": {"display_name": "Web"}, "bench": {"pack": "a"}, **(fields or {})})


def _classes(a, b):
    return versions.changed_classes("web", a, b)


def test_every_schema_property_has_a_class():
    names = set(json.loads((ROOT / "app.schema.json").read_text())["properties"])
    assert names
    assert names <= versions.FIELD_CLASSES.keys(), sorted(names - versions.FIELD_CLASSES.keys())
    assert versions.FIELD_CLASSES.keys() <= names, sorted(versions.FIELD_CLASSES.keys() - names)
    assert set(versions.FIELD_CLASSES.values()) <= {RUNTIME, VERIFICATION, PRESENTATION}
    assert set(versions.FILE_CLASSES.values()) <= {RUNTIME, VERIFICATION, PRESENTATION, versions.DERIVED}


@pytest.mark.parametrize("name,expected", [
    ("docker-compose.yml", RUNTIME),
    ("test.yml", VERIFICATION),
    ("logo.png", PRESENTATION),
    ("logo.svg", PRESENTATION),
    ("notes.txt", RUNTIME),
    ("snippets/wait.sh", RUNTIME),
])
def test_a_file_takes_its_class_when_changed_added_or_removed(repo, name, expected):
    git, _ = repo
    path = f"blueprints/web/{name}"
    start = _put(git, {path: "one"} if name != "docker-compose.yml" else {path: "services: {}\n"})
    changed = _put(git, {path: "two"})
    removed = _put(git, remove=[path])
    assert _classes(start, changed) == {expected}
    assert _classes(changed, removed) == {expected}
    assert _classes(removed, start) == {expected}


def test_the_derived_names_are_the_files_pack_reads():
    derived = {name for name, cls in versions.FILE_CLASSES.items() if cls == versions.DERIVED}
    assert derived == {*pack.NEAT_FILES, f"{pack.HOOKS_DIR}/"}


@pytest.mark.parametrize("name", [*pack.NEAT_FILES, "hooks/verify.sh", "hooks/sub/verify.js"])
def test_a_neat_file_adds_no_class_when_changed_added_or_removed(repo, name):
    git, _ = repo
    path = f"blueprints/web/{name}"
    start = _put(git, {path: "one", "blueprints/web/services.yml": "services: {}\n"})
    changed = _put(git, {path: "two"})
    removed = _put(git, remove=[path])
    assert _classes(start, changed) == frozenset()
    assert _classes(changed, removed) == frozenset()
    assert _classes(removed, start) == frozenset()


def test_a_neat_file_beside_a_changed_file_leaves_that_files_class(repo):
    git, _ = repo
    before = _head()
    after = _put(git, {"blueprints/web/services.yml": "x", "blueprints/web/test.yml": "t"})
    assert _classes(before, after) == {VERIFICATION}
    runtime = _put(git, {"blueprints/web/notes.txt": "x", COMPOSE: "services: {}\n"})
    assert _classes(after, runtime) == {RUNTIME}


def test_a_commit_of_neat_files_that_packs_to_the_same_bytes_has_no_class(repo):
    git, _ = repo
    git("tag", "-a", "web/1.2.0-1", "-m", f"{versions.PASSED} at {'a' * 40}: https://x")
    before = _head()
    folder = versions.ROOT / "blueprints" / "web"
    (folder / "docker-compose.yml").write_text(
        "x-catena:\n  schema: 2\n  hooks:\n    service: web\n    verify:\n      - - sh\n        - -c\n"
        "        - |\n          echo $$HOME\n\nservices:\n  web:\n    image: web:1.2.0\n"
        "    deploy:\n      restart_policy:\n        condition: any\n")
    packed = _put(git)
    assert _classes(before, packed) == {RUNTIME}
    git("tag", "-a", "web/1.2.0-2", "-m", f"{versions.PASSED} at {'b' * 40}: https://x")
    pack.unpack("web", versions.ROOT)
    neat = _put(git)
    assert (folder / "hooks" / "verify.sh").read_text() == "echo $HOME\n"
    assert _classes(packed, neat) == frozenset()
    assert versions.tested_state("web") == (versions.TESTED, "web/1.2.0-2")
    assert versions.plan("web") == "skip web/1.2.0-2"
    assert versions.tested_run("web", neat) == "https://x"


def test_equal_objects_and_files_outside_the_app_change_nothing(repo):
    git, _ = repo
    before = _head()
    after = _put(git, {"notes.txt": "x", "blueprints/other/app.json": "{}"})
    assert _classes(before, after) == frozenset()
    assert _classes(before, before) == frozenset()


def test_a_mode_change_of_the_compose_is_runtime(repo):
    git, _ = repo
    before = _head()
    (versions.ROOT / COMPOSE).chmod(0o755)
    git("add", "-A")
    git("commit", "-qm", "mode")
    assert _classes(before, _head()) == {RUNTIME}


@pytest.mark.parametrize("fields,expected", [
    ({"en": {"display_name": "Webby"}}, PRESENTATION),
    ({"fr": {"display_name": "Toile"}}, PRESENTATION),
    ({"sizing": {"peak_ram_mb": 5}}, PRESENTATION),
    ({"upstream_url": "https://x"}, PRESENTATION),
    ({"categories": ["B"]}, PRESENTATION),
    ({"bench": {"pack": "b"}}, VERIFICATION),
    ({"app_name": "catena-web"}, VERIFICATION),
    ({"schema": 2}, RUNTIME),
    ({"field_nobody_listed": 1}, RUNTIME),
    ({"requires_catena": "0.11.0"}, RUNTIME),
])
def test_an_app_json_field_takes_its_class(repo, fields, expected):
    git, _ = repo
    start = _put(git, {CARD: _card()})
    changed = _put(git, {CARD: _card(fields)})
    assert _classes(start, changed) == {expected}


def test_a_change_of_several_fields_holds_each_class(repo):
    git, _ = repo
    start = _put(git, {CARD: _card()})
    changed = _put(git, {CARD: _card({"en": {"display_name": "B"}, "bench": {"pack": "b"}})})
    assert _classes(start, changed) == {PRESENTATION, VERIFICATION}


def test_a_card_file_changed_in_form_alone_is_presentation(repo):
    git, _ = repo
    start = _put(git, {CARD: _card()})
    changed = _put(git, {CARD: json.dumps(json.loads(_card()), indent=2)})
    assert _classes(start, changed) == {PRESENTATION}


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", "3"])
def test_a_card_file_that_does_not_parse_to_fields_is_runtime(repo, text):
    git, _ = repo
    start = _put(git, {CARD: _card()})
    assert _classes(start, _put(git, {CARD: text})) == {RUNTIME}
    assert _classes(_head(), start) == {RUNTIME}


def test_a_card_that_appears_or_goes_is_compared_with_no_fields(repo):
    git, _ = repo
    before = _put(git, remove=[CARD])
    added = _put(git, {CARD: _card()})
    everything = {PRESENTATION, VERIFICATION, RUNTIME}
    assert _classes(before, added) == everything
    assert _classes(added, _put(git, remove=[CARD])) == everything


def test_the_classes_command_prints_one_per_line(repo, capsys):
    git, _ = repo
    before = _head()
    after = _put(git, {"blueprints/web/logo.png": "r", "blueprints/web/test.yml": "t"})
    assert versions.main(["classes", "web", "--ref", after, "--base", before]) == 0
    assert capsys.readouterr().out == "presentation\nverification\n"
    assert versions.main(["classes", "web", "--ref", after, "--base", after]) == 0
    assert capsys.readouterr().out == ""
    assert versions.main(["classes", "web", "--ref", "HEAD", "--base", before]) == 1
    assert versions.main(["classes", "../web", "--ref", after, "--base", before]) == 1


# The four states.

def _passed(git, name="web/1.2.0-1"):
    git("tag", "-a", name, "-m", f"{versions.PASSED} at {'a' * 40}: https://x/runs/1")


def test_a_verification_diff_leaves_a_tested_app_tested(repo):
    git, _ = repo
    _passed(git)
    _put(git, {"blueprints/web/test.yml": "seed: []"})
    assert versions.tested_state("web") == (versions.TESTED, "web/1.2.0-1")
    assert versions.plan("web") == "skip web/1.2.0-1"


def test_a_presentation_diff_is_the_presentation_state_and_the_plan_names_its_origin(repo):
    git, _ = repo
    _passed(git)
    _put(git, {"blueprints/web/logo.png": "new words"})
    assert versions.tested_state("web") == (versions.PRESENTATION, "web/1.2.0-1")
    assert versions.plan("web") == "create web/1.2.0-2 web/1.2.0-1"


def test_a_presentation_pass_of_an_older_commit_is_skipped(repo):
    git, _ = repo
    older = _put(git, {"blueprints/web/logo.png": "one"})
    _put(git, {"blueprints/web/logo.png": "two"})
    _passed(git)
    _put(git, {"blueprints/web/logo.png": "one"})
    assert versions.tested_state("web", older) == (versions.PRESENTATION, "web/1.2.0-1")
    assert versions.plan("web", older) == "skip web/1.2.0-1"


def test_a_runtime_diff_is_changed_even_beside_presentation(repo):
    git, commit = repo
    _passed(git)
    commit("web:1.3.0")
    _put(git, {"blueprints/web/logo.png": "new words"})
    assert versions.tested_state("web") == (versions.CHANGED, "web/1.2.0-1")
    assert versions.plan("web") == "create web/1.3.0-1"


def test_verification_with_presentation_is_changed_and_creates_a_tag_without_origin(repo):
    git, _ = repo
    _passed(git)
    _put(git, {"blueprints/web/logo.png": "new words", "blueprints/web/test.yml": "seed: []"})
    assert versions.tested_state("web") == (versions.CHANGED, "web/1.2.0-1")
    assert versions.plan("web") == "create web/1.2.0-2"


def test_a_hand_made_tag_is_untested_after_a_verification_diff_and_changed_after_a_presentation_diff(repo):
    git, _ = repo
    git("tag", "web/1.2.0-1")
    _put(git, {"blueprints/web/test.yml": "seed: []"})
    assert versions.tested_state("web") == (versions.UNTESTED, "web/1.2.0-1")
    assert versions.plan("web") == "mark web/1.2.0-1"
    _put(git, {"blueprints/web/logo.png": "new words"})
    assert versions.tested_state("web") == (versions.CHANGED, "web/1.2.0-1")
    assert versions.plan("web") == "create web/1.2.0-2"


def test_needs_run_lists_neither_tested_nor_presentation_apps(repo, capsys):
    git, commit = repo
    _passed(git)
    _put(git, {"blueprints/web/logo.png": "new words"})
    assert versions.main(["tested"]) == 0
    assert capsys.readouterr().out == "web\tpresentation\tweb/1.2.0-1\n"
    assert versions.main(["tested", "--needs-run"]) == 0
    assert capsys.readouterr().out == ""
    commit("web:1.3.0")
    assert versions.main(["tested", "--needs-run"]) == 0
    assert capsys.readouterr().out == "web\n"


# The run a tag carries, and the same change.

def test_tested_run_follows_a_presentation_diff_and_refuses_a_verification_one(repo):
    git, _ = repo
    _passed(git)
    assert versions.tested_run("web") == "https://x/runs/1"
    _put(git, {"blueprints/web/logo.png": "new words"})
    assert versions.tested_run("web") == "https://x/runs/1"
    _put(git, {"blueprints/web/test.yml": "seed: []"})
    assert versions.tested_run("web") is None


def test_tested_run_refuses_a_runtime_diff_and_a_hand_made_tag(repo):
    git, commit = repo
    git("tag", "web/1.2.0-1")
    assert versions.tested_run("web") is None
    _passed(git, "web/1.2.0-2")
    commit("web:1.3.0")
    assert versions.tested_run("web") is None


def _branch_squash(repo, branch_files, squash_files):
    """(sha, base, cand): a branch holding `branch_files`, squashed onto main as `squash_files`."""
    git, _ = repo
    git("branch", "-M", "main")
    base = _head()
    git("checkout", "-q", "-b", "br")
    cand = _put(git, branch_files)
    git("checkout", "-q", "main")
    return _put(git, squash_files), base, cand


def test_a_squash_differing_in_presentation_alone_is_the_same_change(repo):
    sha, base, cand = _branch_squash(repo, {"blueprints/web/logo.png": "a"}, {"blueprints/web/logo.png": "b"})
    assert versions.same_change("web", sha, base, cand)
    assert versions.main(["same", "web", "--ref", sha, "--base", base, "--from", cand]) == 0


def test_a_squash_differing_in_the_tests_is_a_different_change(repo):
    sha, base, cand = _branch_squash(repo, {"blueprints/web/test.yml": "a"}, {"blueprints/web/test.yml": "b"})
    assert not versions.same_change("web", sha, base, cand)


def test_a_squash_with_another_compose_is_a_different_change(repo):
    sha, base, cand = _branch_squash(repo, {COMPOSE: "services:\n  web:\n    image: web:1.3.0\n"},
                                     {COMPOSE: "services:\n  web:\n    image: web:1.4.0\n"})
    assert not versions.same_change("web", sha, base, cand)


def test_main_changing_the_tests_between_the_forks_is_a_different_change(repo):
    git, _ = repo
    git("branch", "-M", "main")
    git("checkout", "-q", "-b", "br")
    cand = _put(git, {"blueprints/web/logo.png": "a"})
    git("checkout", "-q", "main")
    _put(git, {"blueprints/web/test.yml": "moved"})
    base = _head()
    sha = _put(git, {"blueprints/web/logo.png": "a"})
    assert not versions.same_change("web", sha, base, cand)


# The last runtime change.

def test_runtime_change_is_the_newest_commit_that_added_the_app_or_changed_its_runtime(repo, capsys):
    git, commit = repo
    added = _head()
    _put(git, {"blueprints/web/logo.png": "r"})
    _put(git, {"blueprints/web/test.yml": "t"})
    assert versions.runtime_change("web") == added
    commit("web:1.3.0")
    runtime = _head()
    _put(git, {"blueprints/web/logo.png": "again"})
    _outside_file(git, "notes.txt")
    assert versions.runtime_change("web") == runtime
    assert versions.runtime_change("web", added) == added
    assert versions.main(["runtime-change", "web", "--ref", "HEAD"]) == 0
    assert capsys.readouterr().out == runtime + "\n"


def test_runtime_change_counts_a_change_of_a_runtime_card_field(repo):
    git, _ = repo
    _put(git, {CARD: _card()})
    _put(git, {CARD: _card({"en": {"display_name": "B"}})})
    runtime = _put(git, {CARD: _card({"schema": 2})})
    _put(git, {CARD: _card({"schema": 2, "bench": {"pack": "z"}})})
    assert versions.runtime_change("web") == runtime


def test_runtime_change_is_empty_for_an_unknown_app_and_refuses_an_option(repo, capsys):
    assert versions.runtime_change("other") == ""
    assert versions.main(["runtime-change", "other", "--ref", "HEAD"]) == 0
    assert capsys.readouterr().out == ""
    assert versions.main(["runtime-change", "web", "--ref=--output=x"]) == 1


# The version service.

def _labelled(**labels):
    return {"services": {
        name: {"image": f"{name}:1.0", "labels": found} for name, found in labels.items()}}


def test_the_version_service_is_the_only_service_that_carries_a_route_host():
    compose = _labelled(app=["vps.route.host=${DOMAIN_HOST}"], db=["a=b"])
    assert versions.version_service(compose) == "app"
    assert versions.app_version(compose) == "1.0"


def test_the_version_service_is_the_marked_one_among_several_hosts():
    compose = _labelled(admin={"vps.route.host": "a"}, app={"vps.route.host": "b", "vps.route.main": "true"})
    assert versions.version_service(compose) == "app"


@pytest.mark.parametrize("compose", [
    _labelled(admin=["vps.route.host=a"], app=["vps.route.host=b"]),
    _labelled(db=["a=b"]),
    _labelled(),
])
def test_an_app_with_no_single_main_address_has_no_version_service(compose):
    with pytest.raises(versions.VersionError):
        versions.version_service(compose)


def test_version_from_comes_before_the_labels():
    compose = _labelled(app=["vps.route.host=a"], db=["a=b"])
    assert versions.version_service({**compose, "x-catena": {"version_from": "db"}}) == "db"


def test_the_next_tag_of_an_app_reads_the_labels(repo):
    git, _ = repo
    _put(git, {COMPOSE: "services:\n  web:\n    image: web:2.0.1\n    labels:\n      - vps.route.host=x\n"})
    assert versions.next_tag("web", []) == "web/2.0.1-1"


# Classes of a link or a submodule standing where a file stood.

def _replace_with_link(git, path):
    (versions.ROOT / path).unlink()
    (versions.ROOT / path).symlink_to("elsewhere")
    git("add", "-A")
    git("commit", "-qm", "link")
    return _head()


def _replace_with_submodule(git, path):
    git("rm", "-q", "--cached", path)
    (versions.ROOT / path).unlink()
    git("update-index", "--add", "--cacheinfo", f"160000,{_head()},{path}")
    git("commit", "-qm", "submodule")
    return _head()


@pytest.mark.parametrize("name", ["logo.png", "test.yml", "app.json"])
@pytest.mark.parametrize("swap", [_replace_with_link, _replace_with_submodule])
def test_a_light_file_turned_into_a_link_or_a_submodule_is_runtime(repo, name, swap):
    git, _ = repo
    path = f"blueprints/web/{name}"
    start = _put(git, {path: _card() if name == "app.json" else "one"}, remove=())
    swapped = swap(git, path)
    assert _classes(start, swapped) == {RUNTIME}
    assert _classes(swapped, start) == {RUNTIME}


def test_an_executable_bit_on_a_light_file_keeps_its_class(repo):
    git, _ = repo
    start = _put(git, {"blueprints/web/logo.png": "one"})
    (versions.ROOT / "blueprints/web/logo.png").chmod(0o755)
    git("add", "-A")
    git("commit", "-qm", "mode")
    assert _classes(start, _head()) == {PRESENTATION}


# A field differs by its JSON form, not by Python equality.

def test_a_number_written_as_a_float_is_another_value(repo):
    git, _ = repo
    field = lambda value: _card({"field_nobody_listed": {"port": value}})  # noqa: E731
    start = _put(git, {CARD: field(8080)})
    assert _classes(start, _put(git, {CARD: field(8080.0)})) == {RUNTIME}
    start = _head()
    assert _classes(start, _put(git, {CARD: field(True)})) == {RUNTIME}


def test_the_order_of_keys_inside_a_field_is_not_a_difference(repo):
    git, _ = repo
    start = _put(git, {CARD: _card({"sizing": {"peak_ram_mb": 1, "idle_ram_mb": 2}})})
    reordered = _put(git, {CARD: _card({"sizing": {"idle_ram_mb": 2, "peak_ram_mb": 1}})})
    assert _classes(start, reordered) == {PRESENTATION}


# The main address, as catena-admin reads it.

def _routed(**marks):
    """A compose whose services a, b, c each carry vps.route.host; `marks` maps a service to its main label."""
    services = {}
    for name in ("a", "b", "c"):
        labels = [f"vps.route.host={name}.example.test"]
        if name in marks:
            labels.append(f"vps.route.main={marks[name]}")
        services[name] = {"image": f"{name}:{ord(name) - 96}.0", "labels": labels}
    return {"services": services}


@pytest.mark.parametrize("value", ["true", "TRUE", "yes", "1", " true "])
def test_the_last_service_marked_main_is_the_main_address(value):
    assert versions.version_service(_routed(a=value, b=value)) == "b"
    assert versions.app_version(_routed(a=value, b=value)) == "2.0"


def test_a_label_catena_admin_does_not_read_as_true_marks_nothing():
    for value in ("on", "false", "0", ""):
        with pytest.raises(versions.VersionError):
            versions.version_service(_routed(b=value))


def test_the_only_address_needs_no_mark():
    compose = _routed()
    del compose["services"]["b"], compose["services"]["c"]
    assert versions.version_service(compose) == "a"
    with pytest.raises(versions.VersionError):
        versions.version_service(_routed())
