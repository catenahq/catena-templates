#!/usr/bin/env -S uv run --quiet
"""Applies the sizing an app-tests run proposed to blueprints/<app>/app.json.

    sizing_proposal.py apply <app> <result.json>   rewrite `sizing`, print the figures
    sizing_proposal.py check <app> <result.json>   print the proposed figures, or nothing

Only `memory.proposed_sizing.idle_ram_mb` and `peak_ram_mb` of the app's entry in
`apps` are read, each as a positive integer; nothing else of result.json reaches
app.json. Exit 0 with no output when the run proposes nothing.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(os.environ.get("TEMPLATES_ROOT") or Path(__file__).resolve().parent.parent)
FIELDS = ("idle_ram_mb", "peak_ram_mb")
APP = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def proposed(result: dict, app: str) -> dict[str, int]:
    """The figures result.json proposes for `app`; raises ValueError on a figure that is below 1 or not an integer."""
    entry = next((e for e in result.get("apps") or [] if e.get("app") == app), {})
    memory = entry.get("memory")
    prop = memory.get("proposed_sizing") if isinstance(memory, dict) else None
    if not prop:
        return {}
    if not isinstance(prop, dict):
        raise ValueError("proposed_sizing is not an object")
    out = {}
    for key in FIELDS:
        if key not in prop:
            continue
        value = prop[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{key} is not a positive integer")
        out[key] = value
    return out


def apply(app: str, result_path: Path, root: Path = ROOT) -> dict[str, int]:
    """Writes the proposed figures into the app's sizing; returns them ({} when none)."""
    if not APP.match(app):
        raise ValueError(f"{app!r} is not an app slug")
    figures = proposed(json.loads(result_path.read_text()), app)
    if not figures:
        return {}
    path = root / "blueprints" / app / "app.json"
    doc = json.loads(path.read_text())
    doc["sizing"].update(figures)
    path.write_text(json.dumps(doc, indent=2) + "\n")
    return figures


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[0] not in ("apply", "check"):
        print(__doc__, file=sys.stderr)
        return 2
    cmd, app, result = argv
    try:
        if cmd == "apply":
            figures = apply(app, Path(result))
        else:
            figures = proposed(json.loads(Path(result).read_text()), app)
    except (ValueError, OSError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if figures:
        print(" ".join(f"{k}={v}" for k, v in figures.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
