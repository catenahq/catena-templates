"""Unit tests for lib/image_fixes.py: which internal images move for a fix, what the engine is
asked, and what happens to an app's pull request.

The engine is the stand-in of test_app_followers.py; the scan is a dict of image to ids, and
`git` and `gh` are a recorder."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_app_followers import Engine, _compose  # noqa: E402

from lib import image_fixes as fixes  # noqa: E402
from lib.app_followers import FollowError  # noqa: E402

MOVE = {"service": "worker", "repo": "example/worker", "old": "2.1.0", "new_tag": "2.2.0", "fixed": ["CVE-1"]}


class Picks(Engine):
    """Engine picks by service name, the entry names `find` gives."""

    def _answer(self, entry: dict) -> dict:
        return super()._answer({**entry, "name": f"follower:{entry['name']}"})

    def __call__(self, verb: str, payload: dict) -> dict:
        if verb == "discover":
            assert "cve_fix" not in payload  # it would skip the 3-day wait
            self.asked = {e["name"]: e for e in payload["entries"]}
            return {"results": [self._answer(e) for e in payload["entries"]]}
        return super().__call__(verb, payload)


def _find(engine: Engine, **scans: set[str]):
    return fixes.find(_compose(), engine, lambda ref: scans[ref.rsplit(":", 1)[1].replace(".", "_")])


def _scans(before: set[str], after: set[str]) -> dict[str, set[str]]:
    return {"2_1_0": before, "2_2_0": after}


def test_a_version_that_fixes_a_vulnerability_moves_the_image():
    moves, _ = _find(Picks(worker="2.2.0"), **_scans({"CVE-1", "CVE-2"}, {"CVE-2"}))
    assert moves == [MOVE]


@pytest.mark.parametrize(("after", "said"), [
    ({"CVE-1"}, "2.2.0 fixes no high or critical vulnerability"),
    ({"CVE-3"}, "2.2.0 brings CVE-3"),
])
def test_a_version_that_fixes_none_or_brings_one_stays(after, said):
    moves, notes = _find(Picks(worker="2.2.0"), **_scans({"CVE-1"}, after))
    assert not moves
    assert f"worker example/worker:2.1.0 stays: {said}" in notes


def test_no_major_no_part_of_the_app_and_no_image_kept_off_is_asked():
    engine = Picks()
    _, notes = _find(engine)
    assert set(engine.asked) == {"worker", "cache", "sidecar"}
    assert engine.asked["worker"]["policy"] == "minor"
    assert engine.asked["cache"]["policy"] == "patch"
    assert "prosody jitsi/prosody:stable-100 stays: it moves with the app's own update" in notes
    assert "off example/off:1.0.0 stays: vps.auto-update=off" in notes


def test_a_scan_with_no_result_list_is_an_error_and_the_image_is_removed():
    calls = []

    def call(*command: str) -> str:
        calls.append(command[:3])
        return "{}"

    with pytest.raises(FollowError, match="no result list"):
        fixes.scanner("trivy", "/cache", call)("example/worker:2.1.0")
    assert calls[-1] == ("docker", "image", "rm")


class Shell:
    """`gh` and `git`: the app's pull requests and the diffs of the pushed and the new commit."""

    def __init__(self, pulls=(), pushed: str | None = None):
        self.pulls, self.pushed, self.calls = list(pulls), pushed, []

    def __call__(self, *command: str) -> str:
        self.calls.append(" ".join(command))
        if command[:3] == ("gh", "pr", "list"):
            return json.dumps(self.pulls)
        if command[:2] == ("git", "ls-remote"):
            return "sha ref" if self.pushed is not None else ""
        if command[:2] == ("git", "diff"):
            return self.pushed if "FETCH_HEAD" in command[-1] else "new"
        return "https://example.invalid/pull/9\n" if command[:3] == ("gh", "pr", "create") else ""

    def did(self, start: str) -> bool:
        return any(c.startswith(start) for c in self.calls)


def _publish(monkeypatch, shell: Shell, moves=(MOVE,)) -> str:
    monkeypatch.setattr(fixes, "_commit", lambda *args: None)
    return fixes.publish_app("demo", list(moves), "base", Picks(), shell)


def _pull(state: str) -> dict:
    return {"number": 7, "state": state, "title": "fix(demo): worker 2.2.0"}


def test_a_first_fix_opens_a_pull_request_that_merges_itself(monkeypatch):
    shell = Shell()
    _publish(monkeypatch, shell)
    assert shell.did("git push --quiet --force origin HEAD:refs/heads/image-fix/demo")
    assert shell.did("gh pr merge https://example.invalid/pull/9 --auto --squash")


@pytest.mark.parametrize(("pushed", "pushes"), [("new", False), ("old", True)])
def test_an_open_pull_request_is_pushed_only_when_its_change_differs(monkeypatch, pushed, pushes):
    shell = Shell([_pull("OPEN")], pushed)
    _publish(monkeypatch, shell)
    assert shell.did("git push") is pushes
    assert not shell.did("gh pr create") and not shell.did("gh pr merge")


def test_a_version_a_person_refused_is_not_offered_again(monkeypatch):
    shell = Shell([_pull("CLOSED")])
    assert "refused" in _publish(monkeypatch, shell)
    assert not shell.did("git push")


def test_a_pull_request_with_nothing_left_to_fix_is_closed(monkeypatch):
    shell = Shell([_pull("OPEN")])
    _publish(monkeypatch, shell, moves=())
    assert shell.did("gh pr close 7 --delete-branch")


def test_an_app_that_could_not_be_read_keeps_its_pull_request():
    shell = Shell([_pull("OPEN")])
    assert fixes.publish_all({"demo": {"error": "no scan"}}, "base", Picks(), shell) == ([], [])
    assert not shell.calls
