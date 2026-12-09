"""Unit tests for lib/provenance.py, lib/changes.py and lib/app_checks.py,
answered from recorded API responses in tests/fixtures/provenance."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import app_checks, changes, provenance  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "provenance"
NOW = datetime(2026, 10, 20, tzinfo=timezone.utc)
GH = provenance.GITHUB_API
HUB = provenance.HUB_API


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _fetch(pages: dict[str, str]):
    """A fetch answering each url from its fixture; any other url is a 404."""
    def fetch(url: str):
        name = pages.get(url)
        return _fixture(name) if name else None
    return fetch


GITHUB_OK = {
    f"{GH}/repos/example/app": "github_repo.json",
    f"{GH}/repos/example/app/releases?per_page=100": "github_releases.json",
}
HUB_OK = {
    f"{HUB}/repositories/library/redis/": "hub_repo.json",
    f"{HUB}/repositories/library/redis/tags?page_size=100": "hub_tags.json",
}
LABELS = {provenance.SOURCE_LABEL: "https://github.com/example/app"}


def test_a_github_source_old_enough_with_three_releases_passes():
    assert provenance.check_image("ghcr.io/example/app:3.0.0", LABELS, _fetch(GITHUB_OK), NOW) is None


def test_a_draft_release_does_not_count():
    pages = {**GITHUB_OK, f"{GH}/repos/example/app/releases?per_page=100": "github_releases_few.json"}
    failure = provenance.check_image("ghcr.io/example/app:1", LABELS, _fetch(pages), NOW)
    assert failure.startswith("ghcr.io/example/app:1: ")
    assert "1 release(s), needs 3" in failure


def test_a_source_without_a_release_counts_its_tags():
    pages = {f"{GH}/repos/example/app": "github_repo.json",
             f"{GH}/repos/example/app/tags?per_page=100": "github_tags.json"}
    assert provenance.check_image("ghcr.io/example/app:3", LABELS, _fetch(pages), NOW) is None
    pages[f"{GH}/repos/example/app/tags?per_page=100"] = "github_tags_few.json"
    failure = provenance.check_image("ghcr.io/example/app:3", LABELS, _fetch(pages), NOW)
    assert failure == "ghcr.io/example/app:3: example/app has no release and 1 tag(s), needs 3"


def test_a_source_with_a_release_does_not_count_its_tags():
    pages = {**GITHUB_OK, **FEW_RELEASES, f"{GH}/repos/example/app/tags?per_page=100": "github_tags.json"}
    failure = provenance.check_image("ghcr.io/example/app:3", LABELS, _fetch(pages), NOW)
    assert failure == "ghcr.io/example/app:3: example/app has 1 release(s), needs 3"


def test_a_source_under_a_year_old_fails_naming_the_image():
    pages = {**GITHUB_OK, f"{GH}/repos/example/app": "github_young.json"}
    failure = provenance.check_image("ghcr.io/example/app:3", LABELS, _fetch(pages), NOW)
    assert failure == "ghcr.io/example/app:3: example/app is under a year old"


def test_with_the_age_left_out_a_young_source_is_judged_on_its_releases():
    pages = {**GITHUB_OK, f"{GH}/repos/example/app": "github_young.json"}
    assert provenance.check_image("ghcr.io/example/app:3", LABELS, _fetch(pages), NOW, check_age=False) is None
    pages.update(FEW_RELEASES)
    failure = provenance.check_image("ghcr.io/example/app:3", LABELS, _fetch(pages), NOW, check_age=False)
    assert failure == "ghcr.io/example/app:3: example/app has 1 release(s), needs 3"


def test_with_the_age_left_out_a_young_hub_record_is_judged_on_its_pushed_tags():
    pages = {f"{HUB}/repositories/someone/tiny/": "hub_young.json",
             f"{HUB}/repositories/someone/tiny/tags?page_size=100": "hub_tags.json"}
    assert provenance.check_image("someone/tiny:1", {}, _fetch(pages), NOW, check_age=False) is None
    pages[f"{HUB}/repositories/someone/tiny/tags?page_size=100"] = "hub_tags_few.json"
    failure = provenance.check_image("someone/tiny:1", {}, _fetch(pages), NOW, check_age=False)
    assert failure == "someone/tiny:1: Docker Hub repository someone/tiny has 1 pushed tag(s), needs 3"


def test_the_age_is_asked_unless_the_environment_says_false():
    assert provenance.checks_age({})
    assert provenance.checks_age({"PROVENANCE_CHECK_AGE": ""})
    assert provenance.checks_age({"PROVENANCE_CHECK_AGE": "true"})
    assert not provenance.checks_age({"PROVENANCE_CHECK_AGE": "false"})


def test_a_label_naming_a_missing_repository_fails():
    failure = provenance.check_image("ghcr.io/example/app:3", LABELS, _fetch({}), NOW)
    assert "GitHub has no repository example/app" in failure


@pytest.mark.parametrize("source", [
    "https://github.com/example/app",
    "https://github.com/example/app.git",
    "https://github.com/example/app/tree/main/docker",
    "git@github.com:example/app.git",
])
def test_github_addresses_read_as_owner_and_repo(source):
    assert provenance.github_repo(source) == ("example", "app")


def test_other_addresses_are_not_github():
    assert provenance.github_repo("https://gitlab.com/example/app") is None
    assert provenance.github_repo("") is None


def test_an_official_docker_hub_image_without_a_label_is_judged_on_docker_hub():
    assert provenance.check_image("redis:7.4", None, _fetch(HUB_OK), NOW) is None


def test_a_namespaced_docker_hub_image_reads_its_own_repository():
    pages = {
        f"{HUB}/repositories/someone/tiny/": "hub_young.json",
        f"{HUB}/repositories/someone/tiny/tags?page_size=100": "hub_tags_few.json",
    }
    failure = provenance.check_image("someone/tiny:1", {}, _fetch(pages), NOW)
    assert failure == "someone/tiny:1: Docker Hub repository someone/tiny was registered under a year ago"


def test_docker_hub_needs_three_pushed_tags():
    pages = {**HUB_OK, f"{HUB}/repositories/library/redis/tags?page_size=100": "hub_tags_few.json"}
    failure = provenance.check_image("redis:7", None, _fetch(pages), NOW)
    assert "1 pushed tag(s), needs 3" in failure


def test_ghcr_without_a_label_is_judged_by_the_repository_its_path_names():
    assert provenance.check_image("ghcr.io/example/app:3", {}, _fetch(GITHUB_OK), NOW) is None
    pages = {**GITHUB_OK, **FEW_RELEASES}
    failure = provenance.check_image("ghcr.io/example/app/worker:3", None, _fetch(pages), NOW)
    assert failure == "ghcr.io/example/app/worker:3: example/app has 1 release(s), needs 3"
    assert provenance.check_image("ghcr.io/example/gone:3", {}, _fetch(GITHUB_OK), NOW) == (
        "ghcr.io/example/gone:3: GitHub has no repository example/gone")


def test_another_registry_without_a_label_fails_naming_the_image():
    failure = provenance.check_image("quay.io/example/app:3", {}, _fetch(GITHUB_OK), NOW)
    assert failure.startswith("quay.io/example/app:3: ")
    assert "quay.io exposes no dates" in failure


FJ = "https://forge.example.org/api/v1"
FORGEJO_LABELS = {provenance.SOURCE_LABEL: "https://forge.example.org/example/app"}
FORGEJO_OK = {
    f"{FJ}/repos/example/app": "github_repo.json",
    f"{FJ}/repos/example/app/releases?limit=50": "github_releases.json",
}


def test_a_forgejo_source_old_enough_with_three_releases_passes():
    ref = "forge.example.org/example/app:3.0.0"
    assert provenance.check_image(ref, FORGEJO_LABELS, _fetch(FORGEJO_OK), NOW) is None


def test_a_forgejo_source_with_too_few_releases_fails_naming_the_image():
    pages = {**FORGEJO_OK, f"{FJ}/repos/example/app/releases?limit=50": "github_releases_few.json"}
    failure = provenance.check_image("forge.example.org/example/app:3", FORGEJO_LABELS, _fetch(pages), NOW)
    assert failure == "forge.example.org/example/app:3: example/app has 1 release(s), needs 3"


def test_a_forgejo_source_without_a_release_counts_its_tags():
    pages = {f"{FJ}/repos/example/app": "github_repo.json",
             f"{FJ}/repos/example/app/tags?limit=50": "github_tags.json"}
    assert provenance.check_image("forge.example.org/example/app:3", FORGEJO_LABELS, _fetch(pages), NOW) is None


def test_a_forgejo_repository_that_is_missing_fails():
    failure = provenance.check_image("forge.example.org/example/app:3", FORGEJO_LABELS, _fetch({}), NOW)
    assert failure == "forge.example.org/example/app:3: forge.example.org has no repository example/app"


def test_a_forgejo_host_that_does_not_answer_fails_with_its_reason():
    def fetch(url: str):
        raise provenance.ProvenanceError(f"{url} could not be read: timed out")
    failure = provenance.check_image("forge.example.org/example/app:3", FORGEJO_LABELS, fetch, NOW)
    assert failure.startswith("forge.example.org/example/app:3: https://forge.example.org/api/v1/")
    assert "could not be read" in failure


def test_a_forgejo_source_label_does_not_change_the_other_registries():
    failure = provenance.check_image("quay.io/example/app:3", FORGEJO_LABELS, _fetch(FORGEJO_OK), NOW)
    assert "quay.io exposes no dates" in failure


def test_forgejo_addresses_read_as_host_owner_and_repo():
    assert provenance.forgejo_repo("https://Forge.Example.org/example/app.git") == (
        "forge.example.org", "example", "app")
    assert provenance.forgejo_repo("https://forge.example.org:3000/example/app/src/main") == (
        "forge.example.org:3000", "example", "app")
    assert provenance.forgejo_repo("https://github.com/example/app") is None
    assert provenance.forgejo_repo("git@forge.example.org:example/app.git") is None
    assert provenance.forgejo_repo("") is None


@pytest.mark.parametrize("registry,valid", [
    ("docker.io", True), ("github", True), ("forge.example.org", True),
    ("forge.example.org:3000", True), ("localhost:5000", True),
    ("forge", False), ("forge.example.org/path", False), ("Forge.Example.org", False),
])
def test_the_block_schema_accepts_a_forgejo_registry_host(registry, valid):
    import jsonschema
    schema = json.loads((ROOT / "block.schema.json").read_text(encoding="utf-8"))
    block = {"schema": 2, "images": {"app": {"rule": {"kind": "semver", "registry": registry}}}}
    validator = jsonschema.Draft202012Validator(schema)
    assert (not list(validator.iter_errors(block))) is valid


def test_a_label_wins_over_docker_hub():
    pages = {**GITHUB_OK}
    assert provenance.check_image("redis:7", LABELS, _fetch(pages), NOW) is None


HUB_APP = {
    f"{HUB}/repositories/example/app/": "hub_repo.json",
    f"{HUB}/repositories/example/app/tags?page_size=100": "hub_tags.json",
}
FEW_RELEASES = {f"{GH}/repos/example/app/releases?per_page=100": "github_releases_few.json"}


def test_a_hub_image_whose_github_source_has_too_few_releases_passes_on_its_hub_record():
    pages = {**GITHUB_OK, **FEW_RELEASES, **HUB_APP}
    assert provenance.check_image("example/app:3", LABELS, _fetch(pages), NOW) is None


def test_a_hub_image_whose_github_source_is_young_passes_on_its_hub_record():
    pages = {**GITHUB_OK, f"{GH}/repos/example/app": "github_young.json", **HUB_APP}
    assert provenance.check_image("example/app:3", LABELS, _fetch(pages), NOW) is None


def test_the_hub_fallback_fails_when_the_hub_record_is_too_young():
    pages = {**GITHUB_OK, **FEW_RELEASES,
             f"{HUB}/repositories/example/app/": "hub_young.json"}
    failure = provenance.check_image("example/app:3", LABELS, _fetch(pages), NOW)
    assert failure.startswith("example/app:3: example/app has 1 release(s), needs 3; ")
    assert "registered under a year ago" in failure


def test_with_the_age_left_out_the_hub_fallback_takes_a_young_hub_record():
    pages = {**GITHUB_OK, **FEW_RELEASES, **HUB_APP, f"{HUB}/repositories/example/app/": "hub_young.json"}
    assert provenance.check_image("example/app:3", LABELS, _fetch(pages), NOW, check_age=False) is None
    assert "registered under a year ago" in provenance.check_image("example/app:3", LABELS, _fetch(pages), NOW)


def test_the_hub_fallback_fails_when_the_hub_has_too_few_tags():
    pages = {**GITHUB_OK, **FEW_RELEASES, **HUB_APP,
             f"{HUB}/repositories/example/app/tags?page_size=100": "hub_tags_few.json"}
    assert "1 pushed tag(s), needs 3" in provenance.check_image("example/app:3", LABELS, _fetch(pages), NOW)


def test_a_ghcr_image_with_too_few_releases_still_fails_despite_a_hub_record():
    pages = {**GITHUB_OK, **FEW_RELEASES, **HUB_APP}
    failure = provenance.check_image("ghcr.io/example/app:3", LABELS, _fetch(pages), NOW)
    assert failure == "ghcr.io/example/app:3: example/app has 1 release(s), needs 3"


def test_a_missing_github_repository_does_not_fall_back_to_the_hub():
    failure = provenance.check_image("example/app:3", LABELS, _fetch(HUB_APP), NOW)
    assert failure == "example/app:3: GitHub has no repository example/app"


def test_an_unreadable_github_page_does_not_fall_back_to_the_hub():
    def fetch(url: str):
        if url.startswith(GH):
            raise provenance.ProvenanceError(f"{url} answered HTTP 403")
        return _fetch(HUB_APP)(url)
    failure = provenance.check_image("example/app:3", LABELS, fetch, NOW)
    assert "HTTP 403" in failure


def test_own_images_read_the_environment_as_split_ref_yields_them():
    own = provenance.own_images({"PROVENANCE_OWN_IMAGES": "ghcr.io/catenahq/repertoire, redis"})
    assert own == {("ghcr.io", "catenahq/repertoire"), ("docker.io", "library/redis")}
    assert provenance.is_own("ghcr.io/catenahq/repertoire:1.2@sha256:abc", own)
    assert provenance.is_own("redis:7", own)
    assert not provenance.is_own("ghcr.io/catenahq/other:1", own)
    assert provenance.own_images({}) == set()


def test_an_own_image_passes_with_a_line_and_is_not_looked_up(tmp_path, monkeypatch, capsys):
    (tmp_path / "blueprints" / "demo").mkdir(parents=True)
    (tmp_path / "blueprints" / "demo" / "docker-compose.yml").write_text(
        "services:\n  a:\n    image: ghcr.io/catenahq/repertoire:1.0.0\n")
    monkeypatch.setattr(app_checks, "ROOT", tmp_path)
    monkeypatch.setenv("PROVENANCE_OWN_IMAGES", "ghcr.io/catenahq/repertoire")

    def no_lookup(ref):
        raise AssertionError("an own image is not inspected")
    assert app_checks.provenance_errors("demo", labels_of=no_lookup, fetch=_fetch({})) == []
    assert "the repository's own build" in capsys.readouterr().out


def test_the_app_check_script_runs_in_its_own_uv_environment():
    """build/app_check.py declares its own dependencies: run it where only they exist."""
    done = subprocess.run(
        ["uv", "run", "--quiet", str(ROOT / "build" / "app_check.py"), "changed"],
        input="blueprints/foo/docker-compose.yml\nblueprints/foo/app.json\n",
        cwd=ROOT.parent, capture_output=True, text=True, check=False,
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "foo"


def _compose(tmp_path, monkeypatch, body: str):
    (tmp_path / "blueprints" / "demo").mkdir(parents=True, exist_ok=True)
    (tmp_path / "blueprints" / "demo" / "docker-compose.yml").write_text(body)
    monkeypatch.setattr(app_checks, "ROOT", tmp_path)


def test_checker_names_the_release_the_block_requires(tmp_path, monkeypatch):
    _compose(tmp_path, monkeypatch, "x-catena:\n  schema: 2\n  requires_catena: 0.11.12\nservices: {}\n")
    assert app_checks.checker_image("demo") == "ghcr.io/catenahq/catena-admin:v0.11.12"
    _compose(tmp_path, monkeypatch, "x-catena:\n  schema: 2\nservices: {}\n")
    assert app_checks.checker_image("demo") == "ghcr.io/catenahq/catena-admin:latest"


def test_the_checker_command_prints_the_image(tmp_path, monkeypatch, capsys):
    _compose(tmp_path, monkeypatch, "x-catena:\n  schema: 2\n  requires_catena: 0.12.0\nservices: {}\n")
    assert app_checks.main(["checker", "demo"]) == 0
    assert capsys.readouterr().out.strip() == "ghcr.io/catenahq/catena-admin:v0.12.0"


def test_the_checker_command_runs_in_the_script_s_own_uv_environment():
    done = subprocess.run(
        ["uv", "run", "--quiet", str(ROOT / "build" / "app_check.py"), "checker", "nextcloud"],
        cwd=ROOT.parent, capture_output=True, text=True, check=False,
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().startswith("ghcr.io/catenahq/catena-admin:")


def test_an_unreadable_page_fails_the_image_instead_of_crashing():
    def broken(url: str):
        raise provenance.ProvenanceError(f"{url} answered HTTP 503")
    failure = provenance.check_image("redis:7", None, broken, NOW)
    assert failure.startswith("redis:7: ") and "HTTP 503" in failure


@pytest.mark.parametrize("ref,expected", [
    ("redis:7", ("docker.io", "library/redis")),
    ("bitnami/redis:7@sha256:abc", ("docker.io", "bitnami/redis")),
    ("ghcr.io/example/app:3", ("ghcr.io", "example/app")),
    ("quay.io/a/b/c", ("quay.io", "a/b/c")),
    ("registry:5000/app:1", ("registry:5000", "app")),
    ("docker.io/library/nginx", ("docker.io", "library/nginx")),
])
def test_split_ref(ref, expected):
    assert provenance.split_ref(ref) == expected


def test_compose_images_reads_defaults_and_flags_expressions():
    body = (
        "services:\n"
        "  a:\n    image: redis:7.4\n"
        "  b:\n    image: \"${APP_IMAGE:-ghcr.io/example/app:3.0.0}\"\n"
        "  c:\n    image: ${OTHER_IMAGE}\n"
        "  d:\n    image: redis:7.4  # same as a\n"
    )
    refs, unresolved = provenance.compose_images(body)
    assert refs == ["redis:7.4", "ghcr.io/example/app:3.0.0"]
    assert unresolved == ["${OTHER_IMAGE}"]


def test_provenance_errors_checks_every_image_of_an_app(tmp_path, monkeypatch):
    (tmp_path / "blueprints" / "demo").mkdir(parents=True)
    (tmp_path / "blueprints" / "demo" / "docker-compose.yml").write_text(
        "services:\n  a:\n    image: redis:7.4\n  b:\n    image: ghcr.io/example/app:3\n"
        "  c:\n    image: quay.io/example/app:3\n")
    monkeypatch.setattr(app_checks, "ROOT", tmp_path)
    errors = app_checks.provenance_errors(
        "demo", labels_of=lambda ref: {}, fetch=_fetch({**HUB_OK, **GITHUB_OK}))
    assert len(errors) == 1
    assert errors[0].startswith("demo: quay.io/example/app:3: ")


def test_provenance_errors_leave_the_age_out_when_the_environment_says_false(tmp_path, monkeypatch):
    _compose(tmp_path, monkeypatch, "services:\n  a:\n    image: ghcr.io/example/app:3\n")
    pages = {**GITHUB_OK, f"{GH}/repos/example/app": "github_young.json"}
    monkeypatch.delenv("PROVENANCE_CHECK_AGE", raising=False)
    assert app_checks.provenance_errors("demo", labels_of=lambda ref: {}, fetch=_fetch(pages)) == [
        "demo: ghcr.io/example/app:3: example/app is under a year old"]
    monkeypatch.setenv("PROVENANCE_CHECK_AGE", "false")
    assert app_checks.provenance_errors("demo", labels_of=lambda ref: {}, fetch=_fetch(pages)) == []


def test_changed_paths_reduce_to_app_ids():
    paths = [
        "blueprints/nextcloud/docker-compose.yml",
        "blueprints/nextcloud/x-catena.yml",
        "blueprints/nextcloud/app.json",
        "catalog-meta.json",
        "lib/model.py",
        "blueprints/outline/logo.png",
        "blueprints/stray.txt",
        "",
    ]
    assert changes.app_ids(paths) == ["nextcloud", "outline"]


def test_a_card_file_belongs_to_its_app_and_the_catalogs_root_files_to_none():
    assert changes.app_ids([
        "blueprints/outline/app.json", "blueprints/outline/docker-compose.yml",
        "catalog-meta.json", "catalog-aliases.json", "app.schema.json"]) == ["outline"]
    assert changes.app_ids(["catalog-meta.json", "catalog-aliases.json", "app.schema.json"]) == []
    assert changes.app_ids(["blueprints/outline/app.json", "blueprints/kimai/app.json"]) == ["kimai", "outline"]


def test_an_id_that_is_not_a_plain_slug_is_refused(monkeypatch, capsys):
    ids = changes.app_ids(["blueprints/a b$(x)/docker-compose.yml", "blueprints/ok-app/app.json"])
    assert changes.slug_errors(ids) == [
        "'a b$(x)' is not a plain app id (lowercase letters, digits, hyphens)"]
    import io
    monkeypatch.setattr(sys, "stdin", io.StringIO("blueprints/Bad_Id/x.yml\n"))
    assert app_checks.main(["changed"]) == 1
    assert "Bad_Id" in capsys.readouterr().err
