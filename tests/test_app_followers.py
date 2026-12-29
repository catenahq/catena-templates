"""Unit tests for lib/app_followers.py: which images of a Renovate branch's app follow it,
what the engine is asked, and when the branch fails.

The engine is a stand-in: `compose-images` reads the test compose as catena-admin's helper
does (image, label read as its default, the block's rule and policy), and `discover`
answers each entry from the picks a test gives, else a family image with its family's tag
and any other image `up-to-date`."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import app_followers as af  # noqa: E402

FAMILY = {"kind": "pattern", "tag_pattern": r"stable-(\d+)(?:-(\d+))?"}
DATA_TIER = {"postgres", "redis"}


def _compose(web="stable-100", jvb="stable-100", prosody="stable-100", jigasi="stable-100",
             worker="2.1.0", cache="7.4.1-alpine", sidecar="1.2.0", **extra_block) -> str:
    return yaml.safe_dump({
        "x-catena": {"schema": 2, "images": {
            "web": {"rule": FAMILY}, "jvb": {"rule": FAMILY}, "prosody": {"rule": FAMILY},
            "jigasi": {"rule": FAMILY},
            "sidecar": {"rule": {"kind": "semver", "stops": ["1.4.0"]}}}, **extra_block},
        "services": {
            "web": {"image": f"jitsi/web:{web}",
                    "labels": ["vps.route.host=${DOMAIN_HOST}", "vps.route.port=80",
                               "vps.auto-update=${UPDATE_LEVEL:-major}"]},
            "jvb": {"image": f"jitsi/jvb:{jvb}", "ports": ["10000:10000/udp"],
                    "labels": ["vps.auto-update=${UPDATE_LEVEL:-major}"]},
            "prosody": {"image": f"jitsi/prosody:{prosody}", "labels": ["vps.auto-update=${UPDATE_LEVEL:-major}"]},
            "jigasi": {"image": f"jitsi/jigasi:{jigasi}", "labels": ["vps.auto-update=${UPDATE_LEVEL:-major}"]},
            "worker": {"image": f"example/worker:{worker}", "labels": ["vps.auto-update=${UPDATE_LEVEL:-major}"]},
            "cache": {"image": f"redis:{cache}", "labels": ["vps.auto-update=patch"]},
            "sidecar": {"image": f"example/sidecar:{sidecar}", "labels": ["vps.auto-update=major"]},
            "probe": {"image": "busybox:1.38.0@sha256:" + "a" * 64},
            "off": {"image": "example/off:1.0.0", "labels": ["vps.auto-update=off"]},
        },
    }, sort_keys=False)


def _images(compose: str) -> list[dict]:
    """What `helper compose-images` reports for each service of a compose."""
    doc = yaml.safe_load(compose)
    images = (doc.get("x-catena") or {}).get("images") or {}
    out = []
    for name, spec in doc["services"].items():
        ref = spec["image"].split("@", 1)[0]
        repo, tag = ref.rsplit(":", 1)
        svc = {"service": name, "repo": repo, "tag": tag, "data_tier": repo in DATA_TIER}
        label = dict(item.partition("=")[::2] for item in spec.get("labels") or []).get("vps.auto-update")
        if label:
            svc["policy"] = label.split(":-")[-1].rstrip("}")
        for key, field in (("rule", "rule"), ("policy", "block_policy")):
            if (images.get(name) or {}).get(key):
                svc[field] = images[name][key]
        out.append(svc)
    return out


class Engine:
    def __init__(self, **picks: str | None):
        self.picks = picks
        self.asked: dict[str, dict] = {}
        self.young: set[str] = set()  # services whose pick is held unless the wait is skipped

    def __call__(self, verb: str, payload: dict) -> dict:
        if verb == "compose-images":
            return {"files": [{"id": f["id"], "services": _images(f["compose"])} for f in payload["files"]]}
        if verb == "discover":
            self.asked = {e["name"]: e for e in payload["entries"]}
            waits = not payload.get("cve_fix")
            return {"results": [self._answer(e) if e["name"].split(":")[1] not in self.young or not waits
                                else {"verdict": "held", "candidate": None, "reason": "held: too young"}
                                for e in payload["entries"]]}
        if verb == "rewrite-tag":
            (f,) = payload["files"]
            text = f["compose"]
            for edit in f["edits"]:
                old = yaml.safe_load(text)["services"][edit["service"]]["image"]
                text = text.replace(old, f"{old.rsplit(':', 1)[0]}:{edit['new_tag']}")
            return {"files": [{"id": f["id"], "compose": text}]}
        raise AssertionError(verb)

    def _answer(self, entry: dict) -> dict:
        kind, name = entry["name"].split(":", 1)
        # A family image has its family's tag unless the test names it with None.
        default = entry["rule"]["stops"][-1] if kind == "family" else None
        pick = self.picks.get(name, default)
        if pick:
            return {"verdict": "bump", "candidate": pick, "reason": "newest within policy"}
        return {"verdict": "up-to-date", "candidate": None, "reason": "nothing newer within policy"}


def _follow(head: str, engine: Engine, major: bool = False, base: str | None = None) -> af.Plan:
    return af.follow("meet", major, head, base or _compose(), engine)


def test_the_engine_pick_is_checked_on_a_renovate_branch_only():
    engine = Engine(web="stable-102", jvb="stable-101")
    with pytest.raises(af.FollowError, match="Renovate moves stable-100 to stable-101"):
        af.follow("meet", False, _compose(web="stable-101", jvb="stable-101"), _compose(), engine)
    engine = Engine()
    plan = af.follow("meet", False, _compose(web="stable-101", jvb="stable-101"), _compose(), engine,
                     "image-pin/")
    assert not any(name.startswith("watched:") for name in engine.asked)
    assert plan.edits == [{"service": "prosody", "new_tag": "stable-101"},
                          {"service": "jigasi", "new_tag": "stable-101"}]


def _moved_jitsi(**kwargs) -> str:
    return _compose(web="stable-101", jvb="stable-101", **kwargs)


# Branches


def test_a_branch_names_one_app_of_the_repository():
    apps = {"nextcloud", "element", "erpnext-helpdesk"}
    assert af.parse_branch("renovate/element", apps) == ("element", False)
    assert af.parse_branch("renovate/major-17-erpnext-helpdesk", apps) == ("erpnext-helpdesk", True)
    assert af.parse_branch("renovate/github-actions", apps) is None
    assert af.parse_branch("import/element", apps) is None


def test_a_branch_takes_the_prefix_a_repository_names():
    apps = {"repertoire"}
    assert af.parse_branch("image-pin/repertoire", apps, "image-pin/") == ("repertoire", False)
    assert af.parse_branch("renovate/repertoire", apps, "image-pin/") is None
    assert af.parse_branch("image-pin/other", apps, "image-pin/") is None


# Followers


def test_a_follower_within_its_policy_moves_one_major_at_a_time():
    engine = Engine(web="stable-200", jvb="stable-200", prosody="stable-200", jigasi="stable-200",
                    worker="3.0.4")
    plan = _follow(_compose(web="stable-200", jvb="stable-200"), engine, major=True)
    assert engine.asked["follower:worker"] == {"name": "follower:worker", "image": "example/worker",
                                               "current": "2.1.0", "policy": "major", "one_major": True}
    assert {"service": "worker", "new_tag": "3.0.4"} in plan.edits


def test_a_follower_is_capped_at_minor_on_a_renovate_branch_that_moves_no_major():
    engine = Engine(web="stable-101", jvb="stable-101")
    _follow(_moved_jitsi(), engine)
    assert engine.asked["follower:worker"]["policy"] == "minor"
    assert engine.asked["follower:cache"]["policy"] == "patch"
    # Another prefix's name says nothing of the major it moves.
    af.follow("meet", False, _moved_jitsi(), _compose(), engine, "image-pin/")
    assert engine.asked["follower:worker"]["policy"] == "major"


def test_the_wait_holds_a_follower_and_no_tag_renovate_chose():
    engine = Engine(web="stable-101", jvb="stable-101", worker="3.0.4")
    engine.young = {"web", "prosody", "worker"}
    plan = _follow(_moved_jitsi(), engine)
    assert {"service": "prosody", "new_tag": "stable-101"} in plan.edits
    assert "worker example/worker:2.1.0 stays (held: held: too young)" in plan.notes


def test_a_follower_beyond_its_policy_stays():
    engine = Engine(web="stable-101", jvb="stable-101")
    plan = _follow(_moved_jitsi(), engine)
    assert engine.asked["follower:cache"]["policy"] == "patch"
    assert not [e for e in plan.edits if e["service"] == "cache"]
    assert "cache redis:7.4.1-alpine stays (up-to-date: nothing newer within policy)" in plan.notes


def test_a_database_with_no_data_upgrade_moves_no_major():
    head = _compose(web="stable-101", jvb="stable-101", cache="7.4.1-alpine")
    engine = Engine(web="stable-101", jvb="stable-101")
    _follow(head.replace("vps.auto-update=patch", "vps.auto-update=major"), engine)
    assert engine.asked["follower:cache"]["policy"] == af.DATA_TIER_CAP


def test_stops_hold_a_follower_at_the_next_stop():
    engine = Engine(web="stable-101", jvb="stable-101", sidecar="1.4.0")
    plan = _follow(_moved_jitsi(), engine)
    assert engine.asked["follower:sidecar"]["rule"] == {"kind": "semver", "stops": ["1.4.0"]}
    assert {"service": "sidecar", "new_tag": "1.4.0"} in plan.edits


def test_a_digest_pin_an_off_policy_and_a_release_compose_feed_stay_unasked():
    block = {"images": {"worker": {"rule": {"kind": "pattern", "tag_pattern": r"(\d+)\.(\d+)\.(\d+)",
                                            "feed": "compose", "leader": "web"}}}}
    head = yaml.safe_load(_moved_jitsi())
    head["x-catena"]["images"].update(block["images"])
    engine = Engine(web="stable-101", jvb="stable-101")
    plan = _follow(yaml.safe_dump(head, sort_keys=False), engine)
    assert not {"follower:probe", "follower:off", "follower:worker"} & set(engine.asked)
    assert "probe busybox:1.38.0 stays: its pin holds a digest" in plan.notes
    assert "off example/off:1.0.0 stays: vps.auto-update=off" in plan.notes
    assert "worker example/worker:2.1.0 stays: it moves with its leader's release" in plan.notes


def test_a_branch_that_moves_no_watched_image_moves_nothing():
    engine = Engine(worker="3.0.4")
    plan = _follow(_compose(), engine)
    assert plan.edits == [] and engine.asked == {}


# Families


def test_a_family_image_takes_the_watched_images_new_tag():
    engine = Engine(web="stable-101", jvb="stable-101", prosody="stable-101", jigasi="stable-101")
    plan = _follow(_moved_jitsi(), engine)
    assert engine.asked["family:prosody"]["rule"] == {**FAMILY, "stops": ["stable-101"]}
    assert "one_major" not in engine.asked["family:prosody"]
    assert {"service": "prosody", "new_tag": "stable-101"} in plan.edits
    assert {"service": "jigasi", "new_tag": "stable-101"} in plan.edits


def test_a_family_image_lacking_the_new_tag_fails():
    engine = Engine(web="stable-101", jvb="stable-101", jigasi=None)
    with pytest.raises(af.FollowError, match=r"jigasi jitsi/jigasi: its family moves to stable-101, which it lacks"):
        _follow(_moved_jitsi(), engine)


def test_a_family_image_already_on_the_new_tag_is_not_asked():
    engine = Engine(web="stable-101", jvb="stable-101")
    plan = _follow(_moved_jitsi(prosody="stable-101", jigasi="stable-101"), engine)
    assert not {"family:prosody", "family:jigasi"} & set(engine.asked)
    assert plan.edits == []


# The engine's pick for the watched images


def test_a_watched_tag_the_engine_does_not_pick_fails():
    engine = Engine(web="stable-102", jvb="stable-101", prosody="stable-101", jigasi="stable-101")
    with pytest.raises(af.FollowError, match=r"web jitsi/web: Renovate moves stable-100 to stable-101; "
                                             r"the engine picks stable-102 under minor"):
        _follow(_moved_jitsi(), engine)


def test_a_minor_branch_asks_the_watched_images_under_minor_from_the_base_pin():
    engine = Engine(web="stable-101", jvb="stable-101", prosody="stable-101", jigasi="stable-101")
    _follow(_moved_jitsi(), engine)
    assert engine.asked["watched:web"] == {"name": "watched:web", "image": "jitsi/web", "current": "stable-100",
                                           "policy": "minor", "rule": {**FAMILY, "stops": ["stable-101"]}}


def test_a_watched_image_with_no_rule_is_asked_at_its_own_registry():
    base = yaml.safe_dump({"services": {"web": {"image": "ghcr.io/example/web:1.0.0",
                                                "labels": ["vps.route.host=${DOMAIN_HOST}",
                                                           "vps.route.port=80"]}}})
    engine = Engine(web="1.1.0")
    _follow(base.replace("1.0.0", "1.1.0"), engine, base=base)
    assert engine.asked["watched:web"]["rule"] == {"kind": "semver", "registry": "ghcr.io",
                                                   "repo": "example/web", "stops": ["1.1.0"]}
    assert af.plain_rule("example/web") == {"kind": "semver"}


def test_a_major_branch_asks_one_major_at_a_time():
    engine = Engine(web="stable-200", jvb="stable-200", prosody="stable-200", jigasi="stable-200")
    af.follow("meet", True, _compose(web="stable-200", jvb="stable-200"), _compose(), engine)
    assert engine.asked["watched:web"]["policy"] == "major"
    assert engine.asked["watched:web"]["one_major"] is True


def test_the_version_services_block_stops_reach_the_engine():
    engine = Engine(web="stable-101", jvb="stable-101", prosody="stable-101", jigasi="stable-101")
    _follow(_moved_jitsi(stops=["stable-150"]), engine)
    assert engine.asked["watched:web"]["rule"] == {**FAMILY, "stops": ["stable-150", "stable-101"]}
    assert engine.asked["watched:jvb"]["rule"]["stops"] == ["stable-101"]


def test_rewrite_moves_each_edited_service():
    engine = Engine()
    out = af.rewrite(_compose(), [{"service": "worker", "new_tag": "3.0.4"}], engine)
    assert yaml.safe_load(out)["services"]["worker"]["image"] == "example/worker:3.0.4"
