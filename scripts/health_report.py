"""Prints a Markdown report of feed problems that have lasted a while.

Reads data/health.json (written by collect.py). Prints nothing when every
source is fine, so the workflow can close its "feed needs a look" issue.
Problems newer than LASTING_HOURS are left out: a site that is down for one
run should not send an email.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

HEALTH = Path(__file__).resolve().parent.parent / "data" / "health.json"
LASTING_HOURS = 6


def main() -> int:
    try:
        health = json.loads(HEALTH.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"Could not read {HEALTH.name}: {exc}", file=sys.stderr)
        return 0
    now = dt.datetime.now(dt.timezone.utc)
    lasting = []
    for source, p in health.get("problems", {}).items():
        since = dt.datetime.fromisoformat(p["since"].replace("Z", "+00:00"))
        hours = (now - since).total_seconds() / 3600
        if hours >= LASTING_HOURS:
            lasting.append((source, p["problem"], p["since"], hours))
    if not lasting:
        return 0
    print("Some darshan sources have had a problem for a while. The app keeps working: "
          "it shows the last good picture or video, or leaves the temple without one.\n")
    print("| Source | Problem | Since (UTC) |")
    print("|---|---|---|")
    for source, problem, since, hours in sorted(lasting):
        print(f"| `{source}` | {problem.replace('|', '/')} | {since} ({hours / 24:.1f} days) |")
    print(f"\nChecked {health.get('checked_at', '')}. This issue updates itself and closes when all are fixed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
