#!/usr/bin/env -S uv run --quiet
"""Move the internal images of the app an update branch moves.

Usage: build/app_followers.py BRANCH BASE [PREFIX]

BRANCH is the pull request's branch, BASE the commit where it left the base branch, PREFIX
the branch prefix of the updates (default renovate/); the rest of the branch names an app
of blueprints/.
Thin entrypoint; the work lives in lib/app_followers.py. The engine is the binary
CATENA_STACK_UPDATE_BIN names (default catena-stack-update-managed on PATH). It
rewrites the app's services.yml (its docker-compose.yml for an app not held as neat
files); run the render (and build/renovate_rules.py where the repository holds
renovate/rules.json) after it. Exits 1 when the branch
cannot be completed: a watched image the engine moves elsewhere, or a family image
lacking its family's tag.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import app_followers as af  # noqa: E402
from lib.model import BLUEPRINTS, COMPOSE_NAME, ROOT  # noqa: E402
from lib.pack import SERVICES  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print(__doc__, file=sys.stderr)
        return 2
    branch, base, *rest = argv
    prefix = rest[0] if rest else af.PREFIX
    apps = {p.name for p in BLUEPRINTS.iterdir() if p.is_dir()}
    found = af.parse_branch(branch, apps, prefix)
    if found is None:
        print(f"{branch}: not the branch of one app; nothing follows")
        return 0
    app_id, major = found
    packed = BLUEPRINTS / app_id / COMPOSE_NAME
    relative = packed.relative_to(ROOT).as_posix()
    shown = subprocess.run(["git", "-C", str(ROOT), "show", f"{base}:{relative}"],
                           capture_output=True, text=True, check=False)
    if shown.returncode != 0:
        print(f"{relative} at {base}: {shown.stderr.strip()}", file=sys.stderr)
        return 1
    engine = af.engine_command(os.environ.get("CATENA_STACK_UPDATE_BIN") or "catena-stack-update-managed")
    try:
        plan = af.follow(app_id, major, packed.read_text(encoding="utf-8"), shown.stdout, engine, prefix)
        for line in plan.notes:
            print(line)
        if plan.edits:
            target = packed.with_name(SERVICES) if packed.with_name(SERVICES).is_file() else packed
            target.write_text(af.rewrite(target.read_text(encoding="utf-8"), plan.edits, engine),
                              encoding="utf-8")
            for edit in plan.edits:
                print(f"{app_id} {edit['service']} -> {edit['new_tag']}")
    except af.FollowError as exc:
        print(f"{branch} cannot be completed as the update engine reads it:\n{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
