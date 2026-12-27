"""The commands of lib.app_checks that read an app-ci status, a card or a token."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import app_checks  # noqa: E402

RUN = "https://github.com/o/r/actions/runs/5"
SHA = "a" * 40


def _status(state="success", creator="github-actions[bot]", url=RUN, context="app-ci"):
    return json.dumps([{"context": context, "state": state, "creator": {"login": creator}, "target_url": url}])


def _fetch(body):
    seen = []

    def fetch(url):
        seen.append(url)
        return body

    fetch.seen = seen
    return fetch


def test_ci_passed_reads_the_commit_s_statuses_of_the_repository(monkeypatch):
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    fetch = _fetch(json.loads(_status()))
    assert app_checks.ci_passed(SHA, "o/r", fetch)
    assert fetch.seen == [f"https://api.github.com/repos/o/r/commits/{SHA}/statuses?per_page=100"]


def test_ci_passed_judges_the_newest_app_ci_status_only():
    newest_first = json.loads(_status(context="app-tests")) + json.loads(_status(state="failure")) \
        + json.loads(_status())
    assert not app_checks.ci_passed(SHA, "o/r", _fetch(newest_first))


@pytest.mark.parametrize("body", [None, [], json.loads(_status(context="app-tests")),
                                  json.loads(_status(state="error")), json.loads(_status(url=RUN + "/x")),
                                  json.loads(_status(creator="catenahq-renovate[bot]"))])
def test_ci_passed_is_false_for_anything_but_a_success_of_a_run_of_the_repository(body):
    assert not app_checks.ci_passed(SHA, "o/r", _fetch(body))


def test_the_command_exits_by_the_answer_and_one_for_an_unreadable_page(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(app_checks, "ci_passed", lambda sha, repo: True)
    assert app_checks.main(["ci-passed", SHA]) == 0
    monkeypatch.setattr(app_checks, "ci_passed", lambda sha, repo: False)
    assert app_checks.main(["ci-passed", SHA]) == 1

    def broken(sha, repo):
        raise app_checks.provenance.ProvenanceError("unreadable")

    monkeypatch.setattr(app_checks, "ci_passed", broken)
    assert app_checks.main(["ci-passed", SHA]) == 1
    assert "unreadable" in capsys.readouterr().err


@pytest.mark.parametrize("sha,repo", [("abc", "o/r"), (SHA, ""), (SHA, "o"), ("A" * 40, "o/r")])
def test_the_command_refuses_a_bad_commit_or_repository(monkeypatch, sha, repo):
    monkeypatch.setenv("GITHUB_REPOSITORY", repo)
    assert app_checks.main(["ci-passed", sha]) == 1


@pytest.mark.parametrize("bench,answer", [({"pack": "embedded", "plain": True}, "true"),
                                          ({"pack": "embedded", "plain": False}, "false"),
                                          ({"pack": "embedded"}, "false")])
def test_the_plain_command_prints_whether_the_card_opts_in(tmp_path, monkeypatch, capsys, bench, answer):
    (tmp_path / "blueprints" / "web").mkdir(parents=True)
    (tmp_path / "blueprints" / "web" / "app.json").write_text(json.dumps({"bench": bench}))
    monkeypatch.setattr(app_checks, "ROOT", tmp_path)
    assert app_checks.main(["plain", "web"]) == 0
    assert capsys.readouterr().out.strip() == answer


def test_the_schema_admits_bench_plain_as_a_boolean():
    bench = json.loads((ROOT / "app.schema.json").read_text())["properties"]["bench"]["properties"]
    assert bench["plain"]["type"] == "boolean"


def test_the_command_reads_a_token_from_gh_token(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"[]"

    def urlopen(request, timeout):
        seen["auth"] = request.get_header("Authorization")
        return Response()

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GH_TOKEN", "t0k")
    monkeypatch.setattr(app_checks.provenance.urllib.request, "urlopen", urlopen)
    assert app_checks.provenance.http_fetch("https://api.github.com/repos/o/r") == []
    assert seen["auth"] == "Bearer t0k"
