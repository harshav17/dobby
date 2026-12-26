#!/usr/bin/env python3
"""Shows how close the local model gets to a real solution, and how many review rounds it needs, month by month.

Run on the server: sudo python3 /opt/issue-agent/progress.py
"""
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

RESULTS = Path(os.environ.get("STATE_DIR", "/var/lib/issue-agent")) / "results.jsonl"


def report(results):
    months = defaultdict(list)
    for r in results:
        months[r["time"][:7]].append(r)
    lines = ["Month     Jobs  First try  Last try  Approved  Rounds to approval"]
    for month, jobs in sorted(months.items()):
        first = [r["closeness"][0] for r in jobs if r["closeness"][0]]
        final = [r["closeness"][-1] for r in jobs if r["closeness"][-1]]
        rounds = [r["rounds"] for r in jobs if r["approved"]]
        share = f"{len(rounds)} of {len(jobs)}"
        lines.append(f"{month}   {len(jobs):4}  {mean(first, '/5'):>9}  {mean(final, '/5'):>8}  {share:>8}  {mean(rounds):>18}")
    lines.append("\nLatest jobs")
    for r in results[-10:]:
        steps = " > ".join(str(c or "-") for c in r["closeness"])
        lines.append(f"{r['time'][:10]}  {r['job']}: {steps}, {'approved' if r['approved'] else 'not approved'}")
    return "\n".join(lines)


def mean(numbers, unit=""):
    return f"{sum(numbers) / len(numbers):.1f}{unit}" if numbers else "-"


if __name__ == "__main__":
    if not RESULTS.exists():
        sys.exit("No reviewed jobs yet.")
    print(report([json.loads(line) for line in RESULTS.read_text().splitlines()]))
