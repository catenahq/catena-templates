#!/usr/bin/env -S uv run --quiet
"""Write renovate/rules.json, Renovate's rules for the catalog's image pins.

Thin entrypoint; the work lives in lib/renovate_rules.py. Run it after the render
and commit the generated diff -- CI re-runs it and fails the PR if the committed
file drifts.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib.model import SourceError, load_sources  # noqa: E402
from lib.renovate_rules import RulesError, write_rules  # noqa: E402

if __name__ == "__main__":
    try:
        write_rules(load_sources())
    except SourceError as exc:
        print(f"the catalog is not valid:\n{exc}", file=sys.stderr)
        sys.exit(1)
    except RulesError as exc:
        print(f"Renovate cannot be told to read these watched images as the update engine does:\n{exc}",
              file=sys.stderr)
        sys.exit(1)
