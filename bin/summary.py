#!/usr/bin/env python3
"""Weekly summary of the run log (PROPOSAL §5.2): outcomes, and median and 90th-percentile time
per phase. It's what decides whether to change max_open, add a second task, or drop an
optimisation that doesn't pay off.

    summary.py [--days 7] [--dir DIR | --remote URL] [--json]

Reads runs/*.jsonl from a local folder, or from the harness repository's runs branch.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runlog import OUTCOMES, PHASES  # noqa: E402


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile (q in 0..100) of a non-empty list."""
    s = sorted(values)
    k = max(0, min(len(s) - 1, math.ceil(q / 100 * len(s)) - 1))
    return s[k]


def load(lines: list[str]) -> list[dict]:
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a damaged line must not hide the rest
    return out


def summarise(records: list[dict], since: datetime) -> dict:
    recent = [r for r in records if r.get("started_at", "") >= since.strftime("%Y-%m-%dT%H:%M:%SZ")]
    outcomes = {o: 0 for o in sorted(OUTCOMES)}
    for r in recent:
        outcomes[r.get("outcome", "failed")] = outcomes.get(r.get("outcome", "failed"), 0) + 1
    phases = {}
    for p in PHASES:
        values = [r["phases_s"][p] for r in recent if p in r.get("phases_s", {})]
        if values:
            phases[p] = {"n": len(values), "median_s": percentile(values, 50), "p90_s": percentile(values, 90)}
    failed_at = {}
    for r in recent:
        if r.get("outcome") == "failed":
            failed_at[r.get("failed_phase", "?")] = failed_at.get(r.get("failed_phase", "?"), 0) + 1
    agent = [r["phases_s"]["agent"] for r in recent if "agent" in r.get("phases_s", {})]
    compiles = [r["phases_s"].get("agent_compiles", 0) for r in recent if "agent" in r.get("phases_s", {})]
    return {"runs": len(recent), "since": since.strftime("%Y-%m-%d"), "outcomes": outcomes, "phases": phases,
            "failed_at": failed_at,
            "compile_share_of_agent": round(sum(compiles) / sum(agent), 2) if agent and sum(agent) else None,
            "prs_opened": sorted({r["pr"] for r in recent if r.get("outcome") == "pr-opened" and r.get("pr")})}


def render(s: dict) -> str:
    lines = [f"Runs since {s['since']}: {s['runs']}", "", "Outcomes:"]
    lines += [f"  {o:<14} {n}" for o, n in s["outcomes"].items() if n]
    if s["failed_at"]:
        lines += ["", "Failures by phase:"] + [f"  {p:<14} {n}" for p, n in sorted(s["failed_at"].items())]
    lines += ["", f"{'phase':<15}{'n':>4}{'median':>10}{'p90':>10}"]
    for p, v in s["phases"].items():
        lines.append(f"{p:<15}{v['n']:>4}{v['median_s'] / 60:>9.1f}m{v['p90_s'] / 60:>9.1f}m")
    if s["compile_share_of_agent"] is not None:
        lines += ["", f"Share of agent time spent compiling: {s['compile_share_of_agent']:.0%}"]
    if s["prs_opened"]:
        lines += ["", "PRs opened: " + ", ".join(f"#{n}" for n in s["prs_opened"])]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--dir", type=Path, help="a folder holding runs/*.jsonl")
    ap.add_argument("--remote", help="the harness repository (reads its runs branch)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    lines: list[str] = []
    if args.remote:
        from runsbranch import RunsBranch
        rb = RunsBranch(args.remote)
        rb.read("README.md")  # fetch the branch
        root = rb.workdir
    else:
        root = args.dir or Path(".")
    for f in sorted((root / "runs").glob("*.jsonl")):
        lines += f.read_text().splitlines()
    s = summarise(load(lines), datetime.now(timezone.utc) - timedelta(days=args.days))
    print(json.dumps(s, indent=2) if args.json else render(s))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
