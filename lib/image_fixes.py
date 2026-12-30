"""The pull request of an app whose internal image has a newer version fixing a vulnerability.

An internal image moves with its app's own update (lib/app_followers.py), so a published fix
would wait for one. For each such image, `find` asks catena-admin's update engine for the
newest tag its rule and policy allow, in the same major and released 3 days ago or more, and
scans both versions: the image moves when the newer one drops a high or critical
vulnerability that has a fix and brings none. The engine's own scan stays off
(MANAGED_CVE_SCAN_MAX_CANDIDATES=0), since a fix it finds skips the 3 days.

`publish` holds one branch `image-fix/<id>` and one pull request per app, and closes the pull
request of an app with nothing left to fix. The prefix is not Renovate's, which deletes a
`renovate/` branch it did not make. The scan and the tests of the pull request run at once:
its images waited before it opened.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import yaml

from .app_followers import Engine, FollowError, asked_policy, compose_services, discover, rewrite, stays
from .model import BLUEPRINTS, COMPOSE_NAME, ROOT
from .pack import SERVICES
from .renovate_rules import exposed_services, strictest

PREFIX = "image-fix/"

Scan = Callable[[str], set[str]]
Run = Callable[..., str]


def run(*command: str) -> str:
    try:
        proc = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False, timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FollowError(f"{command[0]}: {exc}") from exc
    if proc.returncode != 0:
        raise FollowError(f"{' '.join(command[:4])}: {(proc.stderr or proc.stdout).strip()[-500:]}")
    return proc.stdout


def scanner(binary: str, cache: str, call: Run = run) -> Scan:
    """The ids of an image's high and critical vulnerabilities that have a fix. Docker pulls
    the image, so the pull uses its login."""
    known: dict[str, set[str]] = {}

    def scan(ref: str) -> set[str]:
        if ref not in known:
            call("docker", "pull", "--quiet", ref)
            try:
                out = call(binary, "--cache-dir", cache, "--quiet", "image", "--image-src", "docker",
                           "--scanners", "vuln", "--severity", "HIGH,CRITICAL", "--ignore-unfixed",
                           "--format", "json", ref)
            finally:
                call("docker", "image", "rm", "--force", ref)
            try:
                known[ref] = {v["VulnerabilityID"] for result in json.loads(out)["Results"]
                              for v in result.get("Vulnerabilities") or []}
            except (ValueError, KeyError, TypeError) as exc:
                raise FollowError(f"{ref}: the scan gave no result list: {exc!r}") from exc
        return known[ref]
    return scan


def find(compose: str, engine: Engine, scan: Scan) -> tuple[list[dict[str, Any]], list[str]]:
    """The moves of an app's internal images that fix a vulnerability ({service, repo, old,
    new_tag, fixed}), and one line per image that stays."""
    services = compose_services(engine("compose-images", {"files": [{"id": "app", "compose": compose}]}), "app")
    doc = yaml.safe_load(compose) or {}
    exposed = set(exposed_services(doc))
    watched_repos = {s["repo"] for s in services if s["service"] in exposed}
    # An image of the publisher of an exposed one is a part of the app, released with it.
    publishers = {repo.rpartition("/")[0] for repo in watched_repos} - {""}
    notes: list[str] = []
    asked: dict[tuple[str, str], dict[str, Any]] = {}
    for svc in services:
        key = (svc["repo"], svc["tag"])
        if svc["repo"] in watched_repos or key in asked:
            continue
        reason = stays(svc, doc["services"])
        if not reason and svc["repo"].rpartition("/")[0] in publishers:
            reason = "it moves with the app's own update"
        if reason:
            notes.append(f"{svc['service']} {svc['repo']}:{svc['tag']} stays: {reason}")
            continue
        asked[key] = svc
    if not asked:
        return [], notes

    entries = [{"name": s["service"], "image": s["repo"], "current": s["tag"],
                "policy": strictest(asked_policy(s), "minor"), **({"rule": s["rule"]} if s.get("rule") else {})}
               for s in asked.values()]
    moves = []
    for svc, result in zip(asked.values(), discover(engine, {"entries": entries})):
        label = f"{svc['service']} {svc['repo']}:{svc['tag']}"
        new = result.get("candidate") if result.get("verdict") == "bump" else None
        if not new:
            notes.append(f"{label} stays ({result.get('verdict')}: {result.get('reason', '')})")
            continue
        before, after = scan(f"{svc['repo']}:{svc['tag']}"), scan(f"{svc['repo']}:{new}")
        if after - before:
            notes.append(f"{label} stays: {new} brings {', '.join(sorted(after - before))}")
        elif before - after:
            moves.append({"service": svc["service"], "repo": svc["repo"], "old": svc["tag"],
                          "new_tag": new, "fixed": sorted(before - after)})
        else:
            notes.append(f"{label} stays: {new} fixes no high or critical vulnerability")
    return moves, notes


def find_all(engine: Engine, scan: Scan) -> dict[str, dict[str, Any]]:
    """Per app, its moves and notes, or the error that left it unread."""
    out: dict[str, dict[str, Any]] = {}
    for packed in sorted(BLUEPRINTS.glob(f"*/{COMPOSE_NAME}")):
        try:
            moves, notes = find(packed.read_text(encoding="utf-8"), engine, scan)
            out[packed.parent.name] = {"moves": moves, "notes": notes}
        except FollowError as exc:
            out[packed.parent.name] = {"error": str(exc)}
    return out


def title(app_id: str, moves: list[dict[str, Any]]) -> str:
    return f"fix({app_id}): " + ", ".join(f"{m['repo'].rsplit('/', 1)[-1]} {m['new_tag']}" for m in moves)


def body(moves: list[dict[str, Any]]) -> str:
    rows = "".join(f"| `{m['repo']}` | {m['old']} | {m['new_tag']} | {', '.join(m['fixed'])} |\n" for m in moves)
    return ("Moves internal images of the app to a version, released 3 days ago or more, that fixes high or "
            "critical vulnerabilities and brings none (README.md, \"Fixes of internal images\").\n\n"
            f"| Image | From | To | Fixes |\n|---|---|---|---|\n{rows}\n"
            "Closing this pull request refuses these versions; a newer one opens another.\n")


def _pulls(branch: str, call: Run) -> list[dict[str, Any]]:
    return json.loads(call("gh", "pr", "list", "--head", branch, "--state", "all", "--limit", "100",
                           "--json", "number,title,state"))


def _commit(app_id: str, moves: list[dict[str, Any]], base: str, engine: Engine, call: Run) -> None:
    """The app's moves, rendered, as one commit on the base; HEAD is left on it."""
    call("git", "checkout", "--quiet", "--force", "--detach", base)
    folder = BLUEPRINTS / app_id
    target = folder / SERVICES if (folder / SERVICES).is_file() else folder / COMPOSE_NAME
    edits = [{"service": m["service"], "new_tag": m["new_tag"]} for m in moves]
    target.write_text(rewrite(target.read_text(encoding="utf-8"), edits, engine), encoding="utf-8")
    for tool in ("render.py", "renovate_rules.py"):
        call(sys.executable, str(Path("build") / tool))
    call("git", "add", "--", "blueprints", "renovate")
    call("git", "commit", "--quiet", "-m", title(app_id, moves))


def publish_app(app_id: str, moves: list[dict[str, Any]], base: str, engine: Engine, call: Run = run) -> str:
    """Bring the app's branch and pull request to its moves; returns what was done."""
    branch = PREFIX + app_id
    pulls = _pulls(branch, call)
    current = next((p for p in pulls if p["state"] == "OPEN"), None)
    if not moves:
        if not current:
            return "nothing to fix"
        call("gh", "pr", "close", str(current["number"]), "--delete-branch", "--comment",
             "The base branch has no internal image of this app left to fix.")
        return f"#{current['number']} closed, nothing left to fix"
    name = title(app_id, moves)
    if not current and any(p["state"] == "CLOSED" and p["title"] == name for p in pulls):
        return f"left alone, a closed pull request refused {name}"
    _commit(app_id, moves, base, engine, call)
    if call("git", "ls-remote", "origin", f"refs/heads/{branch}").strip():
        call("git", "fetch", "--quiet", "origin", f"refs/heads/{branch}")
        pushed = call("git", "diff", "--full-index", f"{base}...FETCH_HEAD")
    else:
        pushed = ""
    # A pushed branch with the same change on the same files keeps its checks.
    if pushed != call("git", "diff", "--full-index", base, "HEAD"):
        call("git", "push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{branch}")
    if current:
        call("gh", "api", "-X", "PATCH", f"repos/{{owner}}/{{repo}}/pulls/{current['number']}",
             "-f", f"title={name}", "-f", f"body={body(moves)}")
        return f"#{current['number']} holds {name}"
    url = call("gh", "pr", "create", "--head", branch, "--title", name, "--body", body(moves)).strip()
    call("gh", "pr", "merge", url, "--auto", "--squash")
    return f"{url} opened, {name}"


def publish_all(found: dict[str, dict[str, Any]], base: str, engine: Engine,
                call: Run = run) -> tuple[list[str], list[str]]:
    """One line per app published, and one per app that could not be. An app `find` could not
    read keeps its pull request as it is."""
    lines, failures = [], []
    for app_id, app in found.items():
        if "error" in app:
            continue
        try:
            lines.append(f"{app_id}: {publish_app(app_id, app['moves'], base, engine, call)}")
        except FollowError as exc:
            failures.append(f"{app_id}: {exc}")
    return lines, failures
