"""Unit tests for lib/release_age.py: which images of a `renovate/` branch wait, from when,
and the statuses the pull request reads.

`git` and the GitHub API are stand-ins: a commit is a dict of its compose files."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import release_age as ra  # noqa: E402

REPO = "example/catalog"
SEEN = datetime(2027, 1, 1, 8, 0, tzinfo=timezone.utc)
FILE = "blueprints/demo/services.yml"


def _compose(**images: str) -> str:
    return yaml.safe_dump({"services": {name: {"image": ref} for name, ref in images.items()}})


class Repo:
    """One pull request of the branch renovate/demo, its commits and its comments."""

    def __init__(self, base: dict[str, str], head: dict[str, str]):
        self.commits = {"base": {FILE: _compose(**base)}, "head1": {FILE: _compose(**head)}}
        self.sha = "head1"
        self.comments: list[dict] = []
        self.statuses: dict[str, list[dict]] = {}
        self.ci = {"status": "completed", "conclusion": "skipped"}
        self.reruns: list[str] = []
        self.labels: list[dict] = []

    def push(self, sha: str, **head: str) -> None:
        self.commits[sha] = {FILE: _compose(**head)}
        self.sha = sha

    def git(self, verb: str, *args: str) -> str:
        if verb == "merge-base":
            return "base\n"
        if verb == "diff":
            return FILE + "\n"
        if verb == "ls-tree":
            return args[-1] if args[-1] in self.commits[args[1]] else ""
        commit, path = args[0].split(":", 1)
        return self.commits[commit][path]

    def list(self, path: str) -> list[dict]:
        if "/pulls?" in path:
            return [{"number": 7, "base": {"ref": "main"}, "labels": self.labels,
                     "head": {"ref": "renovate/demo", "sha": self.sha, "repo": {"full_name": REPO}}}]
        if "/comments" in path:
            return self.comments
        return self.statuses.get(path.split("/commits/")[1].split("/")[0], [])

    def pages(self, path: str, key: str) -> list[dict]:
        if key == "workflow_runs":
            return [{"id": 3, "status": "completed"}, {"id": 5, "status": self.ci["status"]}]
        return [{"name": "release age ready", "conclusion": "success"},
                {"name": "ci", "conclusion": self.ci["conclusion"]}]

    def ready(self, after: timedelta = timedelta()) -> bool:
        pull = {"number": 7, "base": {"ref": "main"}, "head": {"sha": self.sha}}
        return ra.ready(pull, REPO, self, self.git, SEEN + after)

    def send(self, method: str, path: str, payload: dict[str, str]) -> None:
        if path.endswith("/rerun"):
            self.reruns.append(path)
        elif "/statuses/" in path:
            self.statuses.setdefault(path.rsplit("/", 1)[1], []).insert(0, payload)
        elif method == "POST":
            self.comments.append({"id": 1, "user": {"login": ra.AUTHOR}, **payload})
        else:
            self.comments[0].update(payload)

    def run(self, after: timedelta = timedelta()) -> dict[str, str]:
        _, failures = ra.hold(REPO, self, self.git, SEEN + after)
        assert not failures
        return self.statuses[self.sha][0]


def _repo() -> Repo:
    return Repo({"web": "ghcr.io/example/web:1.0.0"}, {"web": "ghcr.io/example/web:1.1.0"})


def test_a_tag_seen_first_is_pending_then_green_three_days_later() -> None:
    repo = _repo()
    first = repo.run()
    assert (first["context"], first["state"]) == ("release age", "pending")
    assert first["description"] == "wait ends 2027-01-04 08:00 UTC"
    assert repo.run(timedelta(days=3, seconds=-1))["state"] == "pending"
    assert repo.run(timedelta(days=3))["state"] == "success"


def test_the_checks_start_once_the_wait_is_over() -> None:
    repo = _repo()
    assert not repo.ready()
    repo.run()
    assert not repo.ready(timedelta(days=3, seconds=-1))
    assert not repo.reruns
    assert repo.ready(timedelta(days=3))
    repo.run(timedelta(days=3))
    assert repo.reruns == [f"repos/{REPO}/actions/runs/5/rerun"]


@pytest.mark.parametrize("ci", [
    {"status": "in_progress", "conclusion": "skipped"},
    {"status": "completed", "conclusion": "success"},
])
def test_a_run_that_was_not_held_is_not_started_again(ci: dict[str, str]) -> None:
    repo = _repo()
    repo.ci = ci
    repo.run()
    repo.run(timedelta(days=3))
    assert not repo.reruns


def test_a_docker_hub_image_is_ready_at_once() -> None:
    assert Repo({"web": "nginx:1.0.0"}, {"web": "nginx:1.1.0"}).ready()


def test_a_rebase_keeps_the_first_time() -> None:
    repo = _repo()
    repo.run()
    repo.push("head2", web="ghcr.io/example/web:1.1.0")
    assert repo.run(timedelta(days=3))["state"] == "success"
    assert len(repo.comments) == 1


def test_a_newer_tag_starts_its_own_wait() -> None:
    repo = _repo()
    repo.run()
    repo.push("head2", web="ghcr.io/example/web:1.2.0")
    assert repo.run(timedelta(days=3))["description"] == "wait ends 2027-01-07 08:00 UTC"
    assert repo.run(timedelta(days=6))["state"] == "success"
    assert len(repo.comments) == 1


def test_two_images_wait_for_the_later_one() -> None:
    old = {"web": "ghcr.io/example/web:1.0.0", "search": "docker.elastic.co/example/search:8.0.0"}
    repo = Repo(old, {**old, "web": "ghcr.io/example/web:1.1.0"})
    repo.run()
    repo.push("head2", web="ghcr.io/example/web:1.1.0", search="docker.elastic.co/example/search:8.1.0")
    repo.run(timedelta(days=1))
    assert repo.run(timedelta(days=3))["state"] == "pending"
    assert repo.run(timedelta(days=4))["state"] == "success"


@pytest.mark.parametrize("image", ["nginx", "example/web", "docker.io/example/web", "ghcr.io/catenahq/web"])
def test_docker_hub_and_own_images_are_green_at_once(image: str) -> None:
    repo = Repo({"web": f"{image}:1.0.0"}, {"web": f"{image}:1.1.0"})
    assert repo.run()["state"] == "success"
    assert not repo.comments


@pytest.mark.parametrize("body", [
    "<!-- release-age: {broken -->",
    '<!-- release-age: {"ghcr.io/example/web:1.1.0": "2027-01-01T00:00:00"} -->',
])
def test_an_unreadable_comment_is_pending(body: str) -> None:
    repo = _repo()
    repo.comments = [{"id": 1, "user": {"login": ra.AUTHOR}, "body": body}]
    assert repo.run(timedelta(days=30))["state"] == "pending"


def test_a_comment_of_another_account_records_nothing() -> None:
    repo = _repo()
    forged = ra.comment_body({"ghcr.io/example/web:1.1.0": SEEN - timedelta(days=30)})
    repo.comments = [{"id": 2, "user": {"login": "someone"}, "body": forged}]
    assert repo.run()["state"] == "pending"


def test_an_unreadable_image_list_is_pending() -> None:
    repo = _repo()
    repo.commits["head1"][FILE] = "services: ["
    assert repo.run()["state"] == "pending"


def _states(repo: Repo, context: str) -> list[str]:
    """The states set on the head commit under a context, newest first."""
    return [s["state"] for s in repo.statuses[repo.sha] if s["context"] == context]


def test_the_label_holds_until_it_is_removed() -> None:
    repo = Repo({"web": "nginx:1.0.0"}, {"web": "nginx:1.1.0"})
    repo.labels = [{"name": "dependencies"}, {"name": ra.HOLD_LABEL}]
    repo.run()
    assert _states(repo, ra.HOLD_LABEL) == ["pending"]
    assert _states(repo, ra.CONTEXT) == ["success"]
    assert repo.reruns  # the checks of a held pull request still run
    repo.labels = [{"name": "dependencies"}]
    repo.run(timedelta(hours=1))
    assert _states(repo, ra.HOLD_LABEL) == ["success", "pending"]


def test_an_unchanged_status_is_not_set_again() -> None:
    repo = _repo()
    repo.run()
    repo.run(timedelta(hours=1))
    assert _states(repo, ra.CONTEXT) == ["pending"]
    assert _states(repo, ra.HOLD_LABEL) == ["success"]
