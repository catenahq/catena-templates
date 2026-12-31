#!/usr/bin/env -S uv run --quiet
"""Open a pull request for each app whose internal image has a version fixing a vulnerability.

Usage: build/image_fixes.py find FILE | publish FILE BASE

`find` writes each app's moves to FILE as JSON; `publish` brings the branches and pull
requests to them, from the commit BASE. `publish` checks commits out over the working tree
and pushes: it is for the workflow, with GH_TOKEN and GH_REPO set.
Thin entrypoint; the work lives in lib/image_fixes.py. CATENA_STACK_UPDATE_BIN names the
update engine and CATENA_TRIVY_BIN the scanner (defaults: catena-stack-update-managed and
catena-trivy on PATH); TRIVY_CACHE_DIR is the scanner's cache. Exits 1 when an app could not
be read or published, after the others are done.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import image_fixes as fixes  # noqa: E402
from lib.app_followers import engine_command  # noqa: E402


def main(argv: list[str]) -> int:
    if [len(argv), *argv[:1]] not in ([2, "find"], [3, "publish"]):
        print(__doc__, file=sys.stderr)
        return 2
    engine = engine_command(os.environ.get("CATENA_STACK_UPDATE_BIN") or "catena-stack-update-managed")
    file = Path(argv[1])
    if argv[0] == "find":
        scan = fixes.scanner(os.environ.get("CATENA_TRIVY_BIN") or "catena-trivy",
                             os.environ.get("TRIVY_CACHE_DIR") or "/var/cache/trivy")
        found = fixes.find_all(engine, scan)
        file.write_text(json.dumps(found), encoding="utf-8")
        lines = [f"{app}: {line}" for app, one in found.items() for line in one.get("notes", [])]
        lines += [f"{app}: {m['service']} {m['old']} -> {m['new_tag']} fixes {', '.join(m['fixed'])}"
                  for app, one in found.items() for m in one.get("moves", [])]
        failures = [f"{app}: {one['error']}" for app, one in found.items() if "error" in one]
    else:
        lines, failures = fixes.publish_all(json.loads(file.read_text(encoding="utf-8")), argv[2], engine)
    print("\n".join(lines))
    for failure in failures:
        print(failure, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
