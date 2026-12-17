#!/usr/bin/env python3
"""Claims within our own fleet: expiring entries in claims.json on the runs branch (PROPOSAL §3.4).

An entry: {"target": "3.1", "names": ["lt_of_mpcSet_pos"], "run_id": "...", "platform": "claude",
           "pr": null, "claimed_at": "...", "expires_at": "..."}

An entry counts only while it hasn't expired and, once it names a PR, while that PR is open.
Nothing is ever deleted by hand: stale entries are dropped the next time the file is written.
Claiming is a commit and non-force push; a run that loses the race re-reads and re-decides.

    claims.py list                                  show the live claims
    claims.py claim TARGET --run RUN [--names a,b] [--hours 6] [--live]
    claims.py attach TARGET --run RUN --pr N [--live]
    claims.py release TARGET --run RUN [--live]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runsbranch import RunsBranch  # noqa: E402

FILE = "claims.json"
DEFAULT_HOURS = 6


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def parse(text: str | None) -> list[dict]:
    if not text:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []  # a damaged file must not block the fleet; the next write replaces it
    return [c for c in data.get("claims", []) if isinstance(c, dict) and "target" in c and "expires_at" in c]


def live(claims: list[dict], now: datetime | None = None, open_prs: set[int] | None = None) -> list[dict]:
    """Entries still in force. `open_prs` None means PR state is unknown, so PR-linked entries
    are kept until they expire."""
    now = now or _now()
    out = []
    for c in claims:
        try:
            if _parse(c["expires_at"]) <= now:
                continue
        except ValueError:
            continue
        if c.get("pr") is not None and open_prs is not None and c["pr"] not in open_prs:
            continue
        out.append(c)
    return out


def _dump(claims: list[dict]) -> str:
    return json.dumps({"claims": sorted(claims, key=lambda c: (c["target"], c["claimed_at"]))}, indent=2) + "\n"


class Claims:
    def __init__(self, branch: RunsBranch, now=_now):
        self.branch = branch
        self.now = now

    def read(self, open_prs: set[int] | None = None) -> list[dict]:
        return live(parse(self.branch.read(FILE)), self.now(), open_prs)

    def _edit(self, edit) -> bool:
        """Run `edit(live_claims) -> (new_claims, message) | None` against the newest state."""
        result = {}

        def change(tree: Path):
            current = live(parse((tree / FILE).read_text() if (tree / FILE).exists() else None), self.now())
            outcome = edit(current)
            result["outcome"] = outcome
            if outcome is None:
                return None
            new, message = outcome
            (tree / FILE).write_text(_dump(new))
            return message

        self.branch.update(change)
        return result.get("outcome") is not None

    def claim(self, target: str, run_id: str, names=(), platform: str = "claude",
              hours: float = DEFAULT_HOURS) -> bool:
        """Take `target` for `run_id`, or renew it if this run already holds it. False if another
        run holds it."""
        def edit(current):
            other = [c for c in current if c["target"] == target and c["run_id"] != run_id]
            if other:
                return None
            mine = next((c for c in current if c["target"] == target), None)
            entry = dict(mine or {"target": target, "names": list(names), "run_id": run_id,
                                  "platform": platform, "pr": None, "claimed_at": _ts(self.now())})
            entry["expires_at"] = _ts(self.now() + timedelta(hours=hours))
            rest = [c for c in current if c["target"] != target]
            return rest + [entry], f"claim {target} for {run_id}"
        return self._edit(edit)

    def attach(self, target: str, run_id: str, pr: int, hours: float = DEFAULT_HOURS) -> bool:
        def edit(current):
            mine = next((c for c in current if c["target"] == target and c["run_id"] == run_id), None)
            if mine is None:
                return None
            mine = dict(mine, pr=pr, expires_at=_ts(self.now() + timedelta(hours=hours)))
            return [c for c in current if c["target"] != target] + [mine], \
                f"claim {target}: PR #{pr}"
        return self._edit(edit)

    def release(self, target: str, run_id: str) -> bool:
        def edit(current):
            if not any(c["target"] == target and c["run_id"] == run_id for c in current):
                return None
            return [c for c in current if not (c["target"] == target and c["run_id"] == run_id)], \
                f"release {target} ({run_id})"
        return self._edit(edit)


def main(argv=None) -> int:
    from preflight import load_config
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("list", "claim", "attach", "release"))
    ap.add_argument("target", nargs="?")
    ap.add_argument("--run")
    ap.add_argument("--names", default="")
    ap.add_argument("--pr", type=int)
    ap.add_argument("--hours", type=float, default=DEFAULT_HOURS)
    ap.add_argument("--remote")
    ap.add_argument("--live", action="store_true", help="really push (default: commit locally only)")
    args = ap.parse_args(argv)
    cfg = load_config()
    remote = args.remote or f"https://github.com/{cfg['harness_repo']}.git"
    c = Claims(RunsBranch(remote, live=args.live))
    if args.cmd == "list":
        print(json.dumps(c.read(), indent=2))
        return 0
    if not (args.target and args.run):
        ap.error("TARGET and --run are required")
    ok = {"claim": lambda: c.claim(args.target, args.run, [n for n in args.names.split(",") if n], hours=args.hours),
          "attach": lambda: c.attach(args.target, args.run, args.pr, args.hours),
          "release": lambda: c.release(args.target, args.run)}[args.cmd]()
    for p in c.branch.planned:
        print(f"(dry run) would push: {p}", file=sys.stderr)
    print("ok" if ok else "not changed (held by another run, or nothing to do)")
    return 0 if ok or args.cmd != "claim" else 3


if __name__ == "__main__":
    raise SystemExit(main())
