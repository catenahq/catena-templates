"""lib/swarm_defaults.py: pack fills in the swarm settings a service leaves out; unpack cuts them."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import swarm_defaults as sd  # noqa: E402

RESTART = "    deploy:\n      restart_policy:\n        condition: any\n"
PLACEMENT = "      placement:\n        constraints:\n          - node.labels.catena.role==data\n"
HEAD = "services:\n  web:\n    image: web:1.0\n"


def test_a_service_with_no_deploy_gets_the_restart_policy_after_its_image():
    assert sd.fill(HEAD + "    command: run\n") == HEAD + RESTART + "    command: run\n"


def test_a_service_with_a_deploy_but_no_restart_policy_gets_it_at_the_end_of_the_deploy():
    text = HEAD + "    deploy:\n      mode: global\n    command: run\n"
    assert sd.fill(text) == HEAD + "    deploy:\n      mode: global\n      restart_policy:\n        condition: any\n" \
        "    command: run\n"


def test_a_service_that_mounts_a_volume_gets_the_data_placement():
    text = HEAD + "    volumes:\n      - data:/data\n"
    assert sd.fill(text) == HEAD + RESTART + PLACEMENT + "    volumes:\n      - data:/data\n"


def test_a_host_path_mount_gets_the_data_placement_and_a_tmpfs_does_not():
    assert PLACEMENT in sd.fill(HEAD + "    volumes:\n      - /srv/x:/x\n")
    assert PLACEMENT not in sd.fill(HEAD + "    volumes:\n      - type: tmpfs\n        target: /t\n")


def test_a_volume_less_service_gets_no_placement():
    assert sd.fill(HEAD) == HEAD + RESTART


def test_a_placement_without_constraints_gets_them():
    text = HEAD + "    volumes:\n      - data:/data\n    deploy:\n      placement:\n        preferences: []\n"
    assert "          - node.labels.catena.role==data\n" in sd.fill(text)


def test_a_routed_service_gets_cap_drop_after_its_labels():
    text = HEAD + "    labels:\n      - vps.route.host=x\n    networks:\n      - default\n"
    assert sd.fill(text) == HEAD + RESTART + "    labels:\n      - vps.route.host=x\n" \
        "    cap_drop:\n      - NET_RAW\n    networks:\n      - default\n"


def test_a_service_with_no_route_label_gets_no_cap_drop():
    assert "cap_drop" not in sd.fill(HEAD + "    labels:\n      - a=b\n")


def test_a_value_that_differs_is_kept_as_written():
    text = (HEAD + "    labels:\n      - vps.route.host=x\n    cap_drop:\n      - ALL\n    volumes:\n      - d:/d\n"
            "    deploy:\n      restart_policy:\n        condition: any\n        delay: 5s\n      placement:\n"
            "        constraints:\n          - node.role==manager\n")
    assert sd.fill(text) == text


def test_fill_is_idempotent():
    text = HEAD + "    labels:\n      - vps.route.host=x\n    volumes:\n      - d:/d\n"
    assert sd.fill(sd.fill(text)) == sd.fill(text)


def test_a_comment_stays_where_it_is():
    text = "services:\n  web:\n    image: web:1.0\n    # why\n    command: run\n"
    assert sd.fill(text) == "services:\n  web:\n    image: web:1.0\n" + RESTART + "    # why\n    command: run\n"


def test_unpack_strips_only_values_equal_to_the_default():
    text = (HEAD + RESTART + PLACEMENT + "    labels:\n      - vps.route.host=x\n    cap_drop:\n      - NET_RAW\n"
            "    volumes:\n      - d:/d\n")
    assert sd.strip(text) == HEAD + "    labels:\n      - vps.route.host=x\n    volumes:\n      - d:/d\n"
    kept = HEAD + "    deploy:\n      restart_policy:\n        condition: any\n        delay: 5s\n"
    assert sd.strip(kept) == kept


def test_unpack_keeps_a_default_a_comment_introduces_and_one_fill_would_move():
    commented = HEAD + "    deploy:\n      # why\n      restart_policy:\n        condition: any\n"
    assert sd.strip(commented) == commented
    moved = HEAD + "    command: run\n" + RESTART
    assert sd.strip(moved) == moved
