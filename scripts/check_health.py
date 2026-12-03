"""Fail loudly when a venue has been broken for a while.

Reads run_report.json (written by scraper/run.py) and:

- prints a GitHub Actions ::warning:: for every venue that is error/empty
  this run, and writes a per-venue table to the job summary;
- exits 1 if any venue has been failing for longer than GRACE_HOURS, so the
  scheduled run goes red and GitHub emails the repo owner.

The grace period absorbs one-off flakes (Trylon's widget, CDN hiccups on CI
IPs) — only a sustained streak, like a site redesign, fails the run.

Usage:
    python scripts/check_health.py [--grace-hours N]
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN_REPORT = ROOT / "run_report.json"
GRACE_HOURS = 48
FAILING = ("error", "empty")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grace-hours", type=float, default=GRACE_HOURS)
    args = parser.parse_args()

    report = json.loads(RUN_REPORT.read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    rows, stale = [], []
    for e in report["venues"]:
        if e["status"] not in FAILING:
            continue
        since = e.get("failing_since") or e["scraped_at"]
        hours = (now - datetime.fromisoformat(since)).total_seconds() / 3600
        rows.append((e["venue_id"], e["status"], hours, e.get("error") or ""))
        print(f"::warning title=Scrape {e['status']}: {e['venue_id']}::"
              f"failing for {hours:.0f} h — {e.get('error') or ''}")
        if hours > args.grace_hours:
            stale.append(e["venue_id"])

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            ok = sum(e["status"] == "ok" for e in report["venues"])
            f.write(f"### Scrape health\n\n{ok}/{len(report['venues'])} venues ok"
                    f" · grace period {args.grace_hours:.0f} h\n\n")
            if rows:
                f.write("| Venue | Status | Failing for | Problem |\n|---|---|---|---|\n")
                for vid, status, hours, err in rows:
                    flag = " ⛔" if vid in stale else ""
                    f.write(f"| {vid}{flag} | {status} | {hours:.0f} h | {err} |\n")

    if stale:
        print(f"::error::{len(stale)} venue(s) failing longer than "
              f"{args.grace_hours:.0f} h: {', '.join(stale)}")
        return 1
    print(f"scrape health: {len(rows)} venue(s) failing, none past the grace period")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
