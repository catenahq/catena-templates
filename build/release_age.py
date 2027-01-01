#!/usr/bin/env -S uv run --quiet
"""Hold each update pull request while it is labelled hold-for-review, and until its images
outside Docker Hub are 3 days seen.

Usage: build/release_age.py OWNER/REPO
       build/release_age.py OWNER/REPO NUMBER BASE_REF HEAD_SHA

The first form sets the statuses of every open update pull request and starts the checks of
each one whose wait is over. The second prints `ready=true` or `ready=false` for one pull
request and writes nothing.

Run in a checkout holding every branch, with GH_TOKEN set for `gh`. Thin entrypoint; the
work lives in lib/release_age.py. Exits 1 when a status could not be set or read.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import release_age as ra  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) not in (1, 4):
        print(__doc__, file=sys.stderr)
        return 2
    if len(argv) == 4:
        repo, number, base_ref, sha = argv
        pull = {"number": number, "base": {"ref": base_ref}, "head": {"sha": sha}}
        try:
            over = ra.ready(pull, repo, ra.GitHub(), ra.git, datetime.now(timezone.utc))
        except ra.ReleaseAgeError as exc:
            print(f"the wait cannot be read: {exc}", file=sys.stderr)
            return 1
        print(f"ready={str(over).lower()}")
        return 0
    try:
        lines, failures = ra.hold(argv[0], ra.GitHub(), ra.git, datetime.now(timezone.utc))
    except ra.ReleaseAgeError as exc:
        print(f"the open pull requests cannot be listed: {exc}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    for line in failures:
        print(line, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
