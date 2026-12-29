"""The internal images of an app follow the app's own update, on the update's pull request.

Renovate moves the images of an app's exposed services (renovate/rules.json) on the
branch `renovate/<id>` (minor and patch moves) or `renovate/major-<N>-<id>` (a move to
major N), where `<id>` is an app of the repository; a repository whose app images move
by their release's pin pull request names that branch prefix (`image-pin/<id>`) instead.
Every other image of the app is
internal and moves here, on the same branch, by catena-admin's update engine: its
`helper` verbs (catena-admin payload/engines/stackupdate/FACADE.md) read the packed
compose (`compose-images`), pick tags (`discover`) and rewrite pins (`rewrite-tag`).

`discover` is asked, whatever the age of a tag:
- on a Renovate branch, for each watched image the branch moves, the engine's pick from
  the base's pin, under its policy capped at minor on `renovate/<id>`, or one major at a
  time on a major branch, with Renovate's tag as an upgrade stop, since Renovate leaves
  out a newer tag that is too young; a pick that differs from Renovate's tag fails (a
  release pins its own build, so another prefix asks no pick);
- for each internal image of a family that releases under one tag (its block rule is
  that of a moved watched image and its pin was that image's), the watched image's new
  tag, given as an upgrade stop: a pick short of it fails.

A second `discover` keeps the wait the engine's settings hold and asks, for each other
internal image, the newest tag its rule and policy allow, capped at minor on `renovate/<id>` and one
major at a time otherwise. It holds every entry, since an image may be capped at the version
of another in its batch.

A policy is the strictest of the service's `vps.auto-update` label and the block's
`images.<service>.policy`; a database or cache whose block declares no data upgrade moves
patch and minor at most. An image the engine reads from a release compose (`feed`), a
digest-pinned image and one under the policy `off` stay as they are.
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any, Callable

import yaml

from .model import BLOCK_KEY
from .renovate_rules import exposed_services, strictest
from .versions import version_service

PREFIX = "renovate/"
BRANCH = r"(?:major-(?P<major>\d+)-)?(?P<app>[a-z0-9][a-z0-9-]*)"
# A database or cache image whose block declares no data upgrade moves no major.
DATA_TIER_CAP = "patch+minor"

Engine = Callable[[str, dict[str, Any]], dict[str, Any]]


class FollowError(Exception):
    """The branch cannot be completed as the engine reads it."""


@dataclass
class Plan:
    """The pins to rewrite ({service, new_tag}, as `helper rewrite-tag` takes them) and one
    line per image the run left as it is."""
    edits: list[dict[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def engine_command(binary: str) -> Engine:
    """One `<binary> helper <verb>` call: JSON request on stdin, JSON answer on stdout."""
    def call(verb: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            proc = subprocess.run([binary, "helper", verb], input=json.dumps(payload),
                                  capture_output=True, text=True, check=False, timeout=900)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise FollowError(f"helper {verb}: {exc}") from exc
        if proc.returncode != 0:
            raise FollowError(f"helper {verb} failed (rc={proc.returncode}): "
                              f"{(proc.stderr or proc.stdout).strip()[-1000:]}")
        try:
            return json.loads(proc.stdout)
        except ValueError as exc:
            raise FollowError(f"helper {verb}: not JSON: {exc}") from exc
    return call


def parse_branch(branch: str, apps: set[str], prefix: str = PREFIX) -> tuple[str, bool] | None:
    """The app a branch of the prefix moves and whether it moves a major; None for any
    other branch or an app outside `apps`."""
    found = re.fullmatch(re.escape(prefix) + BRANCH, branch)
    if not found or found["app"] not in apps:
        return None
    return found["app"], found["major"] is not None


def asked_policy(svc: dict[str, Any]) -> str:
    """The policy the engine is asked under for one service of `compose-images`."""
    policy = strictest(svc.get("policy"), svc.get("block_policy"), "major")
    if svc.get("data_tier") and not svc.get("upgrade"):
        policy = strictest(policy, DATA_TIER_CAP)
    return policy


def stays(svc: dict[str, Any], specs: dict[str, Any]) -> str | None:
    """Why an internal image is never moved, None for one the engine is asked about. `specs`
    is the compose's services."""
    if "@" in str((specs.get(svc["service"]) or {}).get("image", "")):
        return "its pin holds a digest"
    if (svc.get("rule") or {}).get("feed"):
        return "it moves with its leader's release"
    if asked_policy(svc) == "off":
        return "vps.auto-update=off"
    return None


def plain_rule(repo: str) -> dict[str, Any]:
    """The rule of an image whose block declares none. The engine reads a rule that names no
    registry as Docker Hub's, so an image of another known registry names its own."""
    host, _, path = repo.partition("/")
    return {"kind": "semver", **({"registry": host, "repo": path} if host in ("ghcr.io", "quay.io") else {})}


def compose_services(answer: dict[str, Any], file_id: str) -> list[dict[str, Any]]:
    found = next((f for f in answer.get("files") or [] if f.get("id") == file_id), None)
    if found is None or "error" in found:
        raise FollowError(f"helper compose-images cannot read the {file_id} compose: "
                          f"{(found or {}).get('error', 'no answer')}")
    return [s for s in found.get("services") or [] if "error" not in s]


def discover(engine: Engine, request: dict[str, Any]) -> list[dict[str, Any]]:
    """The engine's answer per entry; `cve_fix` in the request skips the wait on a new tag."""
    results = engine("discover", request).get("results") or []
    if len(results) != len(request["entries"]):
        raise FollowError(f"helper discover answered {len(results)} of {len(request['entries'])} images")
    return results


def follow(app_id: str, major: bool, head: str, base: str, engine: Engine, prefix: str = PREFIX) -> Plan:
    """What the branch's internal images move to. `head` is the branch's packed compose,
    `base` the packed compose where the branch left the base branch, `prefix` the branch's.
    Only a Renovate branch has the engine's pick asked for each moved watched image, and only
    a Renovate branch's name says it moves no major, which caps every pick at minor."""
    answer = engine("compose-images", {"files": [{"id": "head", "compose": head},
                                                 {"id": "base", "compose": base}]})
    services = compose_services(answer, "head")
    was = {s["service"]: s["tag"] for s in compose_services(answer, "base")}
    doc = yaml.safe_load(head) or {}
    specs = doc.get("services") or {}
    block = doc.get(BLOCK_KEY) or {}
    exposed = set(exposed_services(doc))
    watched_repos = {s["repo"] for s in services if s["service"] in exposed}
    version = version_service(doc)

    plan = Plan()
    # One pin per image ref, named after the first service running it: the rewrite moves
    # every service running the same ref.
    pins: dict[tuple[str, str], dict[str, Any]] = {}
    for svc in services:
        pins.setdefault((svc["repo"], svc["tag"]), svc)

    moved = []  # (svc, its pin on the base)
    for (repo, _), svc in pins.items():
        old = was.get(svc["service"])
        if repo in watched_repos and old and old != svc["tag"]:
            moved.append((svc, old))
    if not moved:
        plan.notes.append(f"{app_id}: the branch moves no watched image")
        return plan

    entries: list[dict[str, Any]] = []
    checks: list[tuple[str, dict[str, Any], str]] = []  # (kind, service, the tag it must reach)
    cap = "minor" if prefix == PREFIX and not major else None
    for svc, old in moved if prefix == PREFIX else []:
        policy = strictest(asked_policy(svc), cap)
        rule = dict(svc.get("rule") or plain_rule(svc["repo"]))
        stops = block.get("stops") or [] if svc["service"] == version else []
        rule["stops"] = [*(rule.get("stops") or []), *stops, svc["tag"]]
        entries.append({"name": f"watched:{svc['service']}", "image": svc["repo"], "current": old,
                        "policy": policy, "rule": rule,
                        **({"one_major": True} if major else {})})
        checks.append(("watched", svc, svc["tag"]))

    for (repo, _), svc in pins.items():
        if repo in watched_repos:
            continue
        name, rule = svc["service"], svc.get("rule") or {}
        policy = asked_policy(svc)
        reason = stays(svc, specs)
        if reason:
            plan.notes.append(f"{name} {repo}:{svc['tag']} stays: {reason}")
            continue
        leaders = {w["tag"] for w, old in moved if rule and w.get("rule") == rule
                   and svc["tag"] in (old, w["tag"])}
        if len(leaders) > 1:
            raise FollowError(f"{name} {repo}: its family moves to {', '.join(sorted(leaders))}; "
                              "it can take one tag only")
        if leaders:
            target = leaders.pop()
            if svc["tag"] == target:
                continue
            entries.append({"name": f"family:{name}", "image": repo, "current": svc["tag"],
                            "policy": policy,
                            "rule": {**rule, "stops": list(rule.get("stops") or []) + [target]}})
            checks.append(("family", svc, target))
            continue
        entries.append({"name": f"follower:{name}", "image": repo, "current": svc["tag"],
                        "policy": strictest(policy, cap), **({"rule": rule} if rule else {}),
                        "one_major": True})
        checks.append(("follower", svc, ""))

    results = discover(engine, {"entries": entries, "cve_fix": True})
    if any(kind == "follower" for kind, _, _ in checks):
        waited = discover(engine, {"entries": entries})
        results = [w if kind == "follower" else r for (kind, _, _), r, w in zip(checks, results, waited)]

    problems = []
    for (kind, svc, want), entry, result in zip(checks, entries, results):
        label = f"{svc['service']} {svc['repo']}"
        candidate = result.get("candidate") if result.get("verdict") == "bump" else None
        said = f"{result.get('verdict')}: {result.get('reason', '')}".rstrip(": ")
        if kind == "watched":
            if candidate != want:
                problems.append(f"{label}: Renovate moves {entry['current']} to {want}; the engine picks "
                                f"{candidate or 'nothing'} under {entry['policy']} ({said})")
        elif kind == "family":
            if candidate != want:
                problems.append(f"{label}: its family moves to {want}, which it lacks within its rule "
                                f"and policy {entry['policy']} ({said})")
            else:
                plan.edits.append({"service": svc["service"], "new_tag": want})
        elif candidate:
            plan.edits.append({"service": svc["service"], "new_tag": candidate})
        else:
            plan.notes.append(f"{label}:{svc['tag']} stays ({said})")
    if problems:
        raise FollowError("\n".join(f"  {p}" for p in problems))
    return plan


def rewrite(compose: str, edits: list[dict[str, str]], engine: Engine) -> str:
    """The compose text with each edit's service moved to its new tag."""
    answer = engine("rewrite-tag", {"files": [{"id": "services", "compose": compose, "edits": edits}]})
    files = answer.get("files") or []
    if len(files) != 1 or "compose" not in files[0]:
        raise FollowError(f"helper rewrite-tag gave no compose: {answer}")
    return files[0]["compose"]
