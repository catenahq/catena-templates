"""ci/run runs each check .github/checks.yml names and refuses any other name, and the
python check reads the contracts checkout beside this one without a token."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CHECKS = yaml.safe_load((ROOT / ".github" / "checks.yml").read_text())["checks"]
CASE = re.compile(r"^  ([a-z][a-z0-9-]*)\)$", re.MULTILINE)


APP_CHECKS = {name: check for name, check in CHECKS.items() if name.startswith("app-")}


def test_ci_run_has_a_case_for_each_check_and_no_other():
    run = (ROOT / "ci" / "run").read_text()
    assert set(CASE.findall(run)) == set(CHECKS) - set(APP_CHECKS)
    assert "\n  app-*)\n" in run


def test_each_app_check_reads_its_app_and_its_tests():
    for name, check in APP_CHECKS.items():
        app = name.removeprefix("app-")
        stem = app.replace("-", "_")
        tests = {str(path.relative_to(ROOT)) for pattern in (f"test_{stem}.py", f"test_{stem}_*.py")
                 for path in (ROOT / "tests").glob(pattern)}
        assert tests, name
        assert {f"blueprints/{app}", "lib", "build", *tests} <= set(check["inputs"]), name
        assert all((ROOT / path).exists() for path in check["inputs"]), name


def test_an_unknown_check_exits_2_naming_the_checks():
    done = subprocess.run(["bash", str(ROOT / "ci" / "run"), "nope"], capture_output=True, text=True,
                          check=False)
    assert done.returncode == 2
    assert "unknown check 'nope'" in done.stderr


def test_the_python_check_reads_contracts_without_a_token():
    siblings = CHECKS["python"]["siblings"]
    assert list(siblings) == ["contracts"]
    assert "token" not in (siblings["contracts"] or {})


def test_the_python_check_tests_the_help_desk_image_on_four_processes():
    run = (ROOT / "ci" / "run").read_text()
    assert "pytest -q -n 4 tests/ images/erpnext-helpdesk" in run
