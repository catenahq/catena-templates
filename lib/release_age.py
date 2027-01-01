"""The statuses that keep Renovate from merging: the hold label, and the wait of an image
outside Docker Hub, counted from the first time the catalog sees it.

On each open pull request of a `renovate/` branch, the commit status `hold-for-review` is
pending while the pull request carries the label of that name, and success without it.

Renovate reads release dates from Docker Hub alone, so its release age holds no other
image. On each of those pull requests, the commit status `release age`
is pending until 3 days after each such image and tag the branch moves was first seen
there, and success from then on; a pull request that moves none is success at once.
Renovate merges a pull request only when every status on it is green.

The scan and the tests of ci.yml run after the wait: its first job asks `ready`, and the
job `ci` is skipped until then. Once the wait is over, `hold` runs that ci run again.

The first-seen times are in one comment on the pull request, read back from the comment
of the job's own account alone, so a rebase or a new commit keeps them. A comment or an
image list that cannot be read leaves the status pending.
"""
from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import yaml

from . import pack, provenance
from .model import BLUEPRINTS, ROOT
from .renovate_rules import image_source, split_image

PREFIX = "renovate/"
CONTEXT = "release age"
# The label that holds a pull request, and the context of the status that says so.
HOLD_LABEL = "hold-for-review"
WORKFLOW = "ci.yml"
# The job of ci.yml that is skipped while the pull request waits.
HELD_JOB = "ci"
WAIT = timedelta(days=3)
# The account of the workflow's GITHUB_TOKEN.
AUTHOR = "github-actions[bot]"
MARK = "<!-- release-age"
_RECORD = re.compile(r"<!-- release-age: (\{.*\}) -->")

Git = Callable[..., str]


class ReleaseAgeError(Exception):
    """A pull request, its images or its comment cannot be read or written."""


def _run(command: list[str], stdin: str | None = None) -> str:
    try:
        proc = subprocess.run(command, input=stdin, capture_output=True, text=True, check=False, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReleaseAgeError(f"{command[0]}: {exc}") from exc
    if proc.returncode != 0:
        raise ReleaseAgeError(f"{' '.join(command)}: {proc.stderr.strip()[-500:]}")
    return proc.stdout


def git(*args: str) -> str:
    return _run(["git", "-C", str(ROOT), *args])


class GitHub:
    """The REST API through `gh`, which reads its token from GH_TOKEN."""

    def list(self, path: str, wrapped: bool = False) -> list[dict[str, Any]]:
        out = _run(["gh", "api", "--paginate", "--slurp", path])
        try:
            pages = json.loads(out)
            return pages if wrapped else [item for page in pages for item in page]
        except (ValueError, TypeError) as exc:
            raise ReleaseAgeError(f"{path}: not a JSON list: {exc}") from exc

    def pages(self, path: str, key: str) -> list[dict[str, Any]]:
        """The items under `key` of an endpoint that wraps its list in an object."""
        return [item for page in self.list(path, wrapped=True) for item in page[key]]

    def send(self, method: str, path: str, payload: dict[str, str]) -> None:
        _run(["gh", "api", "--method", method, path, "--input", "-"], json.dumps(payload))


def _images(run: Git, commit: str, path: str) -> set[str]:
    """The image refs of a compose file at a commit; none where the commit lacks the file."""
    if not run("ls-tree", "--name-only", commit, "--", path).strip():
        return set()
    try:
        doc = yaml.safe_load(run("show", f"{commit}:{path}"))
        return {provenance.resolve_ref(str(spec["image"]))
                for spec in doc["services"].values() if "image" in spec}
    except (yaml.YAMLError, KeyError, TypeError, AttributeError) as exc:
        raise ReleaseAgeError(f"{path} at {commit}: no list of services: {exc!r}") from exc


def moved_images(base_ref: str, head: str, run: Git) -> list[str]:
    """The image refs the branch brings into an app's compose, since it left the base branch."""
    base = run("merge-base", f"origin/{base_ref}", head).strip()
    changed = run("diff", "--name-only", "--no-renames", base, head, "--", BLUEPRINTS.name)
    moved: set[str] = set()
    for path in changed.splitlines():
        if path.rsplit("/", 1)[-1] in (pack.SERVICES, pack.COMPOSE):
            moved |= _images(run, head, path) - _images(run, base, path)
    return sorted(moved)


def waits(ref: str) -> bool:
    """Whether an image waits here: not one of Docker Hub, which Renovate holds itself, and
    not one this organization builds."""
    registry, repo = image_source(split_image(ref)[0])
    if registry == "docker.io" or registry.endswith(".docker.io"):
        return False
    return not (registry == "ghcr.io" and repo.startswith("catenahq/"))


def read_record(body: str) -> dict[str, datetime]:
    """The first-seen time of each image the comment records."""
    found = _RECORD.search(body)
    try:
        record = {ref: datetime.fromisoformat(at) for ref, at in json.loads(found.group(1)).items()}
    except (AttributeError, ValueError, TypeError) as exc:
        raise ReleaseAgeError("the release age comment cannot be read; delete it to start the wait "
                              "again") from exc
    if any(at.tzinfo is None for at in record.values()):
        raise ReleaseAgeError("the release age comment holds a time with no zone; delete it to start "
                              "the wait again")
    return record


def _stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def comment_body(record: dict[str, datetime]) -> str:
    data = json.dumps({ref: at.isoformat() for ref, at in record.items()}, sort_keys=True)
    rows = "".join(f"| `{ref}` | {_stamp(at)} | {_stamp(at + WAIT)} |\n" for ref, at in sorted(record.items()))
    return (f"{MARK}: {data} -->\n"
            f"An image outside Docker Hub waits {WAIT.days} days from the first time the catalog sees "
            f"its version; the status `{CONTEXT}` is pending until then.\n\n"
            f"| Image | First seen | Wait ends |\n|---|---|---|\n{rows}")


def _waiting(pull: dict[str, Any], run: Git) -> list[str]:
    return [ref for ref in moved_images(pull["base"]["ref"], pull["head"]["sha"], run) if waits(ref)]


def _own_comment(comments: str, api: GitHub) -> dict[str, Any] | None:
    return next((c for c in api.list(f"{comments}?per_page=100")
                 if (c.get("user") or {}).get("login") == AUTHOR and str(c.get("body")).startswith(MARK)), None)


def ready(pull: dict[str, Any], repo: str, api: GitHub, run: Git, now: datetime) -> bool:
    """Whether the wait of the pull request is over. Records nothing: an image with no
    first-seen time still waits."""
    images = _waiting(pull, run)
    if not images:
        return True
    own = _own_comment(f"repos/{repo}/issues/{pull['number']}/comments", api)
    record = read_record(own["body"]) if own else {}
    return all(ref in record and now >= record[ref] + WAIT for ref in images)


def release_checks(repo: str, sha: str, api: GitHub) -> bool:
    """Run the newest ci run of a commit again when the wait held its checks back."""
    runs = api.pages(f"repos/{repo}/actions/workflows/{WORKFLOW}/runs"
                     f"?event=pull_request&head_sha={sha}&per_page=100", "workflow_runs")
    if not runs:
        return False
    newest = max(runs, key=lambda item: item["id"])
    if newest["status"] != "completed":
        return False
    jobs = api.pages(f"repos/{repo}/actions/runs/{newest['id']}/jobs?per_page=100", "jobs")
    if not any(job["name"] == HELD_JOB and job["conclusion"] == "skipped" for job in jobs):
        return False
    api.send("POST", f"repos/{repo}/actions/runs/{newest['id']}/rerun", {})
    return True


def judge(pull: dict[str, Any], repo: str, api: GitHub, run: Git, now: datetime) -> tuple[str, str]:
    """The state and description of the pull request's status; records each image seen for
    the first time."""
    images = _waiting(pull, run)
    if not images:
        return "success", "no image outside Docker Hub waits"
    comments = f"repos/{repo}/issues/{pull['number']}/comments"
    own = _own_comment(comments, api)
    record = read_record(own["body"]) if own else {}
    new = [ref for ref in images if ref not in record]
    if new:
        record.update(dict.fromkeys(new, now.replace(microsecond=0)))
        body = {"body": comment_body(record)}
        if own:
            api.send("PATCH", f"repos/{repo}/issues/comments/{own['id']}", body)
        else:
            api.send("POST", comments, body)
    end = max(record[ref] for ref in images) + WAIT
    if now < end:
        return "pending", f"wait ends {_stamp(end)}"
    return "success", f"each image outside Docker Hub was seen {WAIT.days} days ago or more"


def set_status(repo: str, sha: str, state: str, description: str, api: GitHub,
               context: str = CONTEXT) -> None:
    """Set the status unless the commit already reads so: GitHub caps the statuses of one
    commit and context, and the job runs every hour."""
    try:
        current = next((s for s in api.list(f"repos/{repo}/commits/{sha}/statuses?per_page=100")
                        if s.get("context") == context), None)
    except ReleaseAgeError:
        current = None
    if current and (current.get("state"), current.get("description")) == (state, description):
        return
    api.send("POST", f"repos/{repo}/statuses/{sha}",
             {"context": context, "state": state, "description": description})


def hold(repo: str, api: GitHub, run: Git, now: datetime) -> tuple[list[str], list[str]]:
    """Set `hold-for-review` and `release age` on each open pull request of a `renovate/`
    branch of the repository, and start the checks its wait held back; the label holds no
    check back. Returns the lines to print, and one per pull request status or checks that
    could not be set."""
    lines, failures = [], []
    for pull in api.list(f"repos/{repo}/pulls?state=open&per_page=100"):
        head = pull["head"]
        if not head["ref"].startswith(PREFIX) or (head.get("repo") or {}).get("full_name") != repo:
            continue
        label = f"#{pull['number']} {head['ref']}"
        try:
            if any(item["name"] == HOLD_LABEL for item in pull["labels"]):
                lines.append(f"{label}: held by the label {HOLD_LABEL}")
                held = "pending", f"the label {HOLD_LABEL} is on"
            else:
                held = "success", f"no label {HOLD_LABEL}"
            set_status(repo, head["sha"], *held, api, context=HOLD_LABEL)
        except ReleaseAgeError as exc:
            failures.append(f"{label}: {exc}")
        try:
            state, description = judge(pull, repo, api, run, now)
        except ReleaseAgeError as exc:
            lines.append(f"{label}: {exc}")
            state, description = "pending", "the image list or the comment cannot be read; see the job log"
        try:
            started = state == "success" and release_checks(repo, head["sha"], api)
            set_status(repo, head["sha"], state, description, api)
        except ReleaseAgeError as exc:
            failures.append(f"{label}: {exc}")
            continue
        lines.append(f"{label}: {state}, {description}" + ("; checks started" if started else ""))
    return lines, failures
