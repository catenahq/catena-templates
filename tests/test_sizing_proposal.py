"""Unit tests for build/sizing_proposal.py: only the proposed RAM figures reach app.json."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "build"))

import sizing_proposal  # noqa: E402

SRC = (ROOT / "blueprints" / "postiz" / "app.json").read_text()

def _result(proposal, **memory):
    return {"apps": [{"app": "postiz", "memory": dict(memory, proposed_sizing=proposal)}]}


RESULT = _result(
    {"idle_ram_mb": 912, "peak_ram_mb": 1480},
    idle_ram_mb=912, peak_ram_mb=1480, idle_cpu_pct=3, peak_cpu_pct=41,
)


def _tree(tmp_path, result):
    app = tmp_path / "blueprints" / "postiz"
    app.mkdir(parents=True)
    (app / "app.json").write_text(SRC)
    res = tmp_path / "result.json"
    res.write_text(json.dumps(result))
    return res, app / "app.json"


def test_the_proposed_figures_replace_only_those_sizing_fields(tmp_path):
    res, path = _tree(tmp_path, RESULT)
    assert sizing_proposal.apply("postiz", res, tmp_path) == {"idle_ram_mb": 912, "peak_ram_mb": 1480}
    before = json.loads(SRC)
    expect = dict(before, sizing=dict(before["sizing"], idle_ram_mb=912, peak_ram_mb=1480))
    assert json.loads(path.read_text()) == expect


def test_an_empty_proposal_leaves_the_file_alone(tmp_path):
    res, path = _tree(tmp_path, _result({}))
    assert sizing_proposal.apply("postiz", res, tmp_path) == {}
    assert path.read_text() == SRC


def test_the_rewrite_keeps_the_file_format(tmp_path):
    sizing = json.loads(SRC)["sizing"]
    figures = {"idle_ram_mb": sizing["idle_ram_mb"], "peak_ram_mb": sizing["peak_ram_mb"]}
    res, path = _tree(tmp_path, _result(figures))
    sizing_proposal.apply("postiz", res, tmp_path)
    assert path.read_text() == SRC


@pytest.mark.parametrize("bad", [0, -5, 1.5, "900", True, None])
def test_a_figure_below_one_or_not_an_integer_is_refused(tmp_path, bad):
    res, path = _tree(tmp_path, _result({"peak_ram_mb": bad}))
    with pytest.raises(ValueError):
        sizing_proposal.apply("postiz", res, tmp_path)
    assert path.read_text() == SRC


def test_the_figures_of_another_app_are_not_read(tmp_path):
    other = {"app": "n8n", "memory": {"proposed_sizing": {"peak_ram_mb": 99}}}
    res, _ = _tree(tmp_path, {"apps": [other, *RESULT["apps"]]})
    assert sizing_proposal.apply("postiz", res, tmp_path) == {"idle_ram_mb": 912, "peak_ram_mb": 1480}


def test_an_app_name_outside_the_slug_form_is_refused(tmp_path):
    res, _ = _tree(tmp_path, RESULT)
    with pytest.raises(ValueError):
        sizing_proposal.apply("../postiz", res, tmp_path)


def test_check_prints_the_figures(tmp_path, capsys):
    res, _ = _tree(tmp_path, RESULT)
    assert sizing_proposal.main(["check", "postiz", str(res)]) == 0
    assert capsys.readouterr().out.strip() == "idle_ram_mb=912 peak_ram_mb=1480"
