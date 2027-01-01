"""Unit tests for lib/renovate_rules.py: which services are exposed, how each tag rule
kind maps to Renovate's regex versioning, the policy rules, the stops, the images that
fail the generation, and the committed renovate/rules.json.

Each versioning is read here as Renovate's regex versioning reads it (rr.release) and
checked against the version catena-admin payload/engines/tagrule reads from the same tag."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import model, renovate_rules as rr  # noqa: E402


def _compose(slug: str) -> dict:
    """A fresh copy of the app's packed compose."""
    entry = next(e for e in model.load_sources() if e.slug == slug)
    return model.compose_doc(entry.compose_path)


def _label(spec: dict, key: str, value: str | None) -> None:
    """Set (or, with None, drop) one label of a service, in the list form the catalog writes."""
    labels = [item for item in spec.get("labels") or [] if not item.startswith(f"{key}=")]
    spec["labels"] = labels + ([f"{key}={value}"] if value is not None else [])


def _rules(slug: str, compose: dict | None = None) -> tuple[list[dict], list[str]]:
    return rr.app_rules(slug, compose if compose is not None else _compose(slug))


def _image_rules(rules: list[dict], dep: str) -> list[dict]:
    return [r for r in rules if r.get("matchDepNames") == [dep]]


def _watched(slug: str, dep: str, compose: dict | None = None) -> dict:
    rules, problems = _rules(slug, compose)
    assert problems == []
    found = _image_rules(rules, dep)
    assert found, f"{dep} is not watched in {slug}"
    return found[0]


def _allowed(rule: dict, tag: str) -> bool:
    """Whether Renovate may propose the tag: it reads under the versioning and passes
    allowedVersions (a /regex/ or a <= comparator)."""
    if rr.release(rule["versioning"], tag) is None:
        return False
    allowed = rule.get("allowedVersions")
    if not allowed:
        return True
    if allowed.startswith("/"):
        return rr.python_regex(allowed[1:-1]).fullmatch(tag) is not None
    limit = rr.release(rule["versioning"], allowed.removeprefix("<="))
    return rr.compare(rr.release(rule["versioning"], tag), limit) <= 0


def _update_type(rule: dict, current: str, new: str) -> str:
    """Renovate's update type: major when the first part differs, minor the second, else patch."""
    a, b = rr.release(rule["versioning"], current), rr.release(rule["versioning"], new)
    return "major" if a[0] != b[0] else "minor" if a[1] != b[1] else "patch"


# Exposure


def test_the_version_service_and_routed_services_are_exposed():
    assert rr.exposed_services(_compose("wordpress")) == ["wp", "nginx"]
    assert rr.exposed_services(_compose("dependency-track")) == ["frontend", "apiserver"]


def test_a_published_port_exposes_a_service_and_expose_none_does_not():
    assert rr.exposed_services(_compose("beszel")) == ["app"]


def test_expose_labels_expose_a_service():
    assert rr.exposed_services(_compose("coturn")) == ["coturn"]
    assert rr.exposed_services(_compose("mailserver")) == ["dms", "roundcube", "mta-sts"]
    compose = _compose("beszel")
    _label(compose["services"]["agent"], "vps.expose.none", None)
    _label(compose["services"]["agent"], "vps.expose.tcp", "45876")
    assert rr.exposed_services(compose) == ["app", "agent"]


def test_only_the_exposed_images_are_enabled():
    rules, problems = _rules("plane")
    assert problems == []
    assert [r["matchDepNames"] for r in rules if r.get("enabled")] == [["makeplane/plane-proxy"]]


def test_an_image_an_exposed_service_runs_is_watched_for_every_service_running_it():
    rules, _ = _rules("erpnext")
    assert [r["matchDepNames"] for r in rules if "matchDepNames" in r] == [["frappe/erpnext"]]
    rules, _ = _rules("zammad")
    assert [r["matchDepNames"] for r in rules if "matchDepNames" in r] == [["zammad/zammad"]]


def test_the_group_rule_disables_every_image_of_the_app_and_names_both_files():
    rules, _ = _rules("nextcloud")
    assert rules[0] == {"matchManagers": ["docker-compose"],
                        "matchFileNames": ["blueprints/nextcloud/services.yml",
                                           "blueprints/nextcloud/docker-compose.yml"],
                        "groupName": "nextcloud", "enabled": False}
    assert all(r["matchFileNames"] == ["blueprints/nextcloud/services.yml"] for r in rules[1:])


def test_an_app_not_held_as_neat_files_is_matched_on_its_compose():
    rules, _ = rr.app_rules("nextcloud", _compose("nextcloud"), neat=False)
    assert rules[0]["matchFileNames"] == ["blueprints/nextcloud/docker-compose.yml"]


# Rule kinds


def test_semver_without_a_rule_locks_the_pins_suffix():
    rule = _watched("nextcloud", "nextcloud")
    assert rule["versioning"] == r"regex:^v?(?<major>\d+)\.(?<minor>\d+)\.(?<patch>\d+)-apache$"
    assert "allowedVersions" not in rule
    assert not _allowed(rule, "36.0.0-fpm")
    assert rr.release(rule["versioning"], "35.0.4-apache") == [35, 0, 4]
    assert _update_type(rule, "35.0.3-apache", "35.0.4-apache") == "patch"
    assert _update_type(rule, "35.0.3-apache", "36.0.0-apache") == "major"


def test_semver_with_the_images_own_registry_and_a_stop_below_the_pin_needs_nothing_more():
    rule = _watched("windshift", "ghcr.io/windshiftapp/windshift")
    assert rule["versioning"] == r"regex:^v?(?<major>\d+)\.(?<minor>\d+)\.(?<patch>\d+)$"
    assert "allowedVersions" not in rule and "overridePackageName" not in rule


def test_a_rule_stop_above_the_pin_caps_the_versions():
    compose = _compose("windshift")
    compose["services"]["windshift"]["image"] = "ghcr.io/windshiftapp/windshift:v0.8.1"
    rule = _watched("windshift", "ghcr.io/windshiftapp/windshift", compose)
    assert rule["allowedVersions"] == "<=v0.8.5"
    assert _allowed(rule, "v0.8.5") and not _allowed(rule, "v0.9.0")


def test_a_block_stop_caps_the_version_service_in_the_pins_tag_form():
    compose = _compose("postiz")
    compose["services"]["postiz"]["image"] = "ghcr.io/gitroomhq/postiz-app:v2.20.0"
    assert _watched("postiz", "ghcr.io/gitroomhq/postiz-app", compose)["allowedVersions"] == "<=v2.25.3"
    compose = _compose("nextcloud")
    compose["x-catena"]["stops"] = ["37.0.0", "36.0.0"]
    rule = _watched("nextcloud", "nextcloud", compose)
    assert rule["allowedVersions"] == "<=36.0.0-apache"
    assert _allowed(rule, "36.0.0-apache") and not _allowed(rule, "36.0.1-apache")


@pytest.mark.parametrize("tag,stop,form", [
    ("v2.26.2", "2.25.3", "v2.25.3"),
    ("35.0.3-apache", "36.0.0", "36.0.0-apache"),
    ("v0.9.6", "v0.8.5", "v0.8.5"),
    ("7.3.1-0029", "8.0.0-0001", "8.0.0-0001"),
])
def test_a_stop_takes_the_pins_text_around_its_numbers_where_it_has_none(tag, stop, form):
    assert rr.stop_form(tag, stop) == form


def test_a_stop_beside_a_regex_filter_fails():
    compose = _compose("zammad")
    for image in compose["x-catena"]["images"].values():
        image["rule"]["stops"] = ["8.0.0-0001"]
    _, problems = _rules("zammad", compose)
    assert len(problems) == 1 and "beside allowedVersions" in problems[0]


def test_semver_with_a_tag_pattern_and_a_foreign_repository():
    compose = _compose("zammad")
    compose["services"]["elasticsearch"]["ports"] = ["9200:9200"]
    rule = _watched("zammad", "docker.elastic.co/elasticsearch/elasticsearch", compose)
    assert rule["allowedVersions"] == r"/^(?:\d+\.\d+\.\d+)$/"
    assert rule["overridePackageName"] == "library/elasticsearch"
    assert rr.release(rule["versioning"], "8.19.26") == [8, 19, 26]
    assert not _allowed(rule, "8.19.26-arm64")
    assert _update_type(rule, "8.19.25", "8.19.26") == "patch"


def test_build_suffix_reads_the_build_and_a_build_move_is_a_patch():
    rule = _watched("zammad", "zammad/zammad")
    assert rule["allowedVersions"] == r"/^(?:\d+\.\d+\.\d+-\d+)$/"
    assert rr.release(rule["versioning"], "7.3.2-0001") == [7, 3, 2, 1]
    assert rr.compare(rr.release(rule["versioning"], "7.3.1-0030"), rr.release(rule["versioning"], "7.3.1-0029")) > 0
    assert _update_type(rule, "7.3.1-0029", "7.3.1-0030") == "patch"


def test_build_suffix_tag_pattern_holds_the_major():
    rule = _watched("erpnext-helpdesk", "ghcr.io/catenahq/erpnext-helpdesk")
    assert _allowed(rule, "v16.56.0-1") and not _allowed(rule, "v17.0.0-1")


def test_partial_line_locks_the_pins_major():
    compose = _compose("nextcloud")
    compose["x-catena"].setdefault("images", {})["db"] = {"rule": {"kind": "partial_line"}}
    compose["services"]["db"]["ports"] = ["5432:5432"]
    rule = _watched("nextcloud", "postgres", compose)
    assert rule["allowedVersions"] == r"/^18\.\d+(?:\.\d+)?-alpine$/"
    assert rr.release(rule["versioning"], "18.8-alpine") == [18, 8, 0]
    assert rr.release(rule["versioning"], "18.8.1-alpine") == [18, 8, 1]
    assert _allowed(rule, "18.8-alpine") and not _allowed(rule, "19.0-alpine")


def test_pattern_with_five_groups():
    rule = _watched("collabora", "collabora/code")
    assert rule["versioning"] == (r"regex:^(?:(?<major>\d+)\.(?<minor>\d+)\.(?<patch>\d+)"
                                  r"\.(?<build>\d+)\.(?<revision>\d+))$")
    assert rr.release(rule["versioning"], "26.04.6.2.2") == [26, 4, 6, 2, 2]
    assert _update_type(rule, "26.04.6.2.1", "26.04.6.2.2") == "patch"


def test_pattern_with_an_optional_trailing_group_reads_it_as_zero():
    rule = _watched("onlyoffice", "onlyoffice/documentserver")
    assert rr.release(rule["versioning"], "10.0.1") == [10, 0, 1]
    assert rr.compare(rr.release(rule["versioning"], "10.0.0"), rr.release(rule["versioning"], "10.0.0.0")) == 0
    assert rr.compare(rr.release(rule["versioning"], "10.0.0.1"), rr.release(rule["versioning"], "10.0.0")) > 0


def test_flat_pattern_with_fixed_width_groups_orders_as_the_joined_number():
    rule = _watched("nextcloud", "ghcr.io/nextcloud-releases/aio-talk")
    assert rule["versioning"] == r"regex:^(?:(?<patch>\d{8})_(?<build>\d{6}))$"
    newer, older = rr.release(rule["versioning"], "20261210_000000"), rr.release(rule["versioning"], "20261202_125732")
    assert rr.compare(newer, older) > 0
    assert _update_type(rule, "20261202_125732", "20261210_000000") == "patch"


def test_pattern_with_two_groups_reads_them_as_minor_and_patch():
    rule = _watched("element", "jitsi/jvb")
    assert rule["versioning"] == r"regex:^(?:stable-(?<minor>\d+)(?:-(?<patch>\d+))?)$"
    assert rr.release(rule["versioning"], "stable-11032") == [0, 11032, 0]
    assert rr.release(rule["versioning"], "stable-11031-1") == [0, 11031, 1]
    assert _update_type(rule, "stable-11031", "stable-11032") == "minor"
    assert _update_type(rule, "stable-11031", "stable-11031-1") == "patch"


def test_pattern_order_names_the_groups_most_significant_first():
    rule = {"kind": "pattern", "tag_pattern": r"(\d+)\.(\d+)\.(\d+)-(\d+)\.(\d+)", "order": [4, 5, 1, 2, 3]}
    assert rr.pattern_versioning(rule) == (r"^(?:(?<patch>\d+)\.(?<build>\d+)\.(?<revision>\d+)-"
                                           r"(?<major>\d+)\.(?<minor>\d+))$")


def test_a_group_order_leaves_out_is_not_read():
    rule = {"kind": "pattern", "tag_pattern": r"(\d+)\.(\d+)\.([a-z]+)", "order": [1, 2]}
    assert rr.pattern_versioning(rule) == r"^(?:(?<minor>\d+)\.(?<patch>\d+)\.(?:[a-z]+))$"


def test_a_pattern_of_more_than_five_parts_fails():
    rule = {"kind": "pattern", "tag_pattern": r"(\d+)\.(\d+)\.(\d+)-(\d+)\.(\d+)\.(\d+)"}
    with pytest.raises(rr.RulesError, match="at most 5"):
        rr.pattern_versioning(rule)


def test_a_flat_pattern_with_six_groups_is_disabled_when_internal_and_fails_when_exposed():
    rules, problems = _rules("plane")
    assert problems == [] and _image_rules(rules, "pgsty/silo") == []
    compose = _compose("plane")
    compose["services"]["minio"]["ports"] = ["9000:9000"]
    _, problems = _rules("plane", compose)
    assert len(problems) == 1 and "pgsty/silo (minio)" in problems[0] and "flat" in problems[0]


def test_a_pin_on_the_scheme_migrate_from_leaves_fails():
    compose = _compose("element")
    compose["services"]["jvb"]["image"] = "jitsi/jvb:unstable-2026-01-01"
    _, problems = _rules("element", compose)
    assert len(problems) == 1 and "migrate_from" in problems[0]


def test_a_compose_feed_is_disabled_when_internal_and_fails_when_exposed():
    rules, problems = _rules("immich")
    assert problems == [] and _image_rules(rules, "ghcr.io/immich-app/postgres") == []
    compose = _compose("immich")
    compose["services"]["db"]["ports"] = ["5432:5432"]
    _, problems = _rules("immich", compose)
    assert len(problems) == 1 and "release compose" in problems[0]


def test_github_releases_are_read_with_a_tag_prefix_and_fail_without_one():
    rule = _watched("n8n", "n8nio/n8n")
    assert rule["overrideDatasource"] == "github-releases" and rule["overridePackageName"] == "n8n-io/n8n"
    assert rule["extractVersion"] == "^n8n@(?<version>.+)$"
    compose = _compose("windshift")
    compose["x-catena"]["images"]["windshift"]["rule"]["registry"] = "github"
    _, problems = _rules("windshift", compose)
    assert len(problems) == 1 and "GitHub releases" in problems[0]


def test_two_tags_of_one_watched_image_fail():
    compose = _compose("nextcloud")
    pinned = compose["services"]["app"]["image"].rpartition(":")[2]
    compose["services"]["cron"]["image"] = "nextcloud:35.0.2-apache"
    _, problems = _rules("nextcloud", compose)
    assert len(problems) == 1 and f"35.0.2-apache, {pinned}" in problems[0]


def test_a_rule_only_catena_admin_holds_fails_naming_the_app():
    compose = _compose("healthchecks")
    compose["x-catena"].pop("images", None)
    _, problems = _rules("healthchecks", compose)
    assert len(problems) == 1
    assert problems[0].startswith("blueprints/healthchecks: healthchecks/healthchecks (app):")
    assert "registry.go" in problems[0]


@pytest.mark.parametrize("ref,dep,tag", [
    ("docker.io/rocketchat/rocket.chat:8.8.2", "docker.io/rocketchat/rocket.chat", "8.8.2"),
    ("library/postgres:18.7-alpine", "postgres", "18.7-alpine"),
    ("busybox:1.38.0@sha256:abc", "busybox", "1.38.0"),
    ("registry.example:5000/team/app", "registry.example:5000/team/app", None),
    ("${APP_IMAGE:-ghcr.io/example/app:3.0.0}", "ghcr.io/example/app", "3.0.0"),
])
def test_the_dependency_name_is_the_image_as_written_without_tag_digest_or_library(ref, dep, tag):
    assert rr.split_image(ref) == (dep, tag)


def test_suffix_escaping_quotes_only_regex_metacharacters():
    assert rr.quote_meta("-fpm-alpine") == "-fpm-alpine"
    assert rr.quote_meta(".1+x") == r"\.1\+x"


# Policy


@pytest.mark.parametrize("level,refused", [("minor", ["major"]), ("patch+minor", ["major"]),
                                           ("patch", ["major", "minor"])])
def test_a_policy_below_major_disables_the_update_types_it_refuses(level, refused):
    compose = _compose("docuseal")
    _label(compose["services"]["docuseal"], "vps.auto-update", level)
    rules = _image_rules(_rules("docuseal", compose)[0], "docuseal/docuseal")
    assert rules[0]["enabled"] is True
    assert rules[1]["matchUpdateTypes"] == refused and rules[1]["enabled"] is False


def test_policy_off_disables_the_image():
    compose = _compose("docuseal")
    _label(compose["services"]["docuseal"], "vps.auto-update", "off")
    rules = _image_rules(_rules("docuseal", compose)[0], "docuseal/docuseal")
    assert len(rules) == 1 and rules[0]["enabled"] is False


def test_a_variable_label_reads_as_its_default_and_the_block_policy_can_hold_it():
    assert len(_image_rules(_rules("docuseal")[0], "docuseal/docuseal")) == 1
    compose = _compose("docuseal")
    compose["x-catena"]["images"] = {"docuseal": {"policy": "patch"}}
    rules = _image_rules(_rules("docuseal", compose)[0], "docuseal/docuseal")
    assert rules[1]["matchUpdateTypes"] == ["major", "minor"]


def test_the_strictest_policy_of_the_services_sharing_an_image_holds():
    compose = _compose("espocrm")
    _label(compose["services"]["cron"], "vps.auto-update", "minor")
    rules = _image_rules(_rules("espocrm", compose)[0], "espocrm/espocrm")
    assert rules[1]["matchUpdateTypes"] == ["major"]


def test_an_unlabelled_watched_service_fails():
    compose = _compose("gatus")
    compose["services"]["base"]["ports"] = ["8081:8081"]
    _, problems = _rules("gatus", compose)
    assert len(problems) == 1 and "busybox (base)" in problems[0] and "no vps.auto-update label" in problems[0]


def test_a_label_without_a_policy_default_fails():
    compose = _compose("docuseal")
    _label(compose["services"]["docuseal"], "vps.auto-update", "${UPDATE_LEVEL}")
    _, problems = _rules("docuseal", compose)
    assert len(problems) == 1 and "reads as no policy" in problems[0]


# The generated file


def test_the_generation_fails_listing_every_unmappable_image(monkeypatch):
    def broken(app_id, compose, neat=True):
        return [], [f"blueprints/{app_id}: x (y): z"]

    monkeypatch.setattr(rr, "app_rules", broken)
    with pytest.raises(rr.RulesError) as exc:
        rr.catalog_rules(model.load_sources()[:2])
    assert len(str(exc.value).splitlines()) == 2


def test_the_committed_rules_file_is_the_generators_output():
    assert rr.RULES_PATH.read_text(encoding="utf-8") == rr.rules_text(rr.catalog_rules(model.load_sources()))
