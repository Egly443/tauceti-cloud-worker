#!/usr/bin/env python3
"""Per-run timing record (docs/PROPOSAL.md §5.2), appended to runs/YYYY-MM.jsonl on the runs branch.

In a run:
    log = RunLog.start(trigger="schedule")
    with log.phase("preflight"):
        ...
    log.set(job="author", target="3.1 lt_of_mpcSet_pos")
    log.finish("pr-opened", branch)       # appends one JSON line and pushes

From the shell (used by the agent's procedures):
    runlog.py phase NAME SECONDS          add to a phase in the pending record
    runlog.py finish OUTCOME [--live]     append the pending record to the runs branch
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runsbranch import RunsBranch  # noqa: E402

OUTCOMES = {"pr-opened", "pr-updated", "fixed", "rebased", "nothing-to-do",
            "gave-up", "verify-broken", "failed"}
PHASES = ("clone", "preflight", "prepare_wait", "digest", "agent", "agent_compiles", "verify", "publish")
PENDING = Path("runlog.pending.json")  # in the run's working folder


def now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class RunLog:
    run_id: str
    started_at: str
    trigger: str = "schedule"
    platform: str = "claude"
    job: str | None = None
    target: str | None = None
    pr: int | None = None
    outcome: str | None = None
    phases_s: dict = field(default_factory=dict)
    prepare: dict = field(default_factory=dict)
    verify: dict = field(default_factory=dict)
    disk_peak_gb: float | None = None
    failed_phase: str | None = None
    first_error: str | None = None
    notes: str = ""

    @classmethod
    def start(cls, trigger: str = "schedule", platform: str = "claude") -> "RunLog":
        t = now()
        return cls(f"{t:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}", t.strftime("%Y-%m-%dT%H:%M:%SZ"),
                   trigger, platform)

    # ---- recording ---------------------------------------------------------------------

    def add(self, name: str, seconds: float) -> None:
        if name not in PHASES:
            raise ValueError(f"unknown phase {name!r}; expected one of {PHASES}")
        self.phases_s[name] = round(self.phases_s.get(name, 0) + seconds, 1)

    @contextmanager
    def phase(self, name: str, clock=time.monotonic):
        t0 = clock()
        try:
            yield
        except Exception as e:
            self.failed_phase = name
            self.first_error = (str(e).strip().splitlines() or [type(e).__name__])[0][:300]
            raise
        finally:
            self.add(name, clock() - t0)

    def set(self, **fields) -> None:
        for k, v in fields.items():
            if not hasattr(self, k):
                raise AttributeError(k)
            setattr(self, k, v)

    def sample_disk(self, path: str = "/") -> None:
        used = shutil.disk_usage(path).used / 1e9
        self.disk_peak_gb = round(max(self.disk_peak_gb or 0, used), 1)

    # ---- output ------------------------------------------------------------------------

    def record(self) -> dict:
        if self.outcome not in OUTCOMES:
            raise ValueError(f"outcome {self.outcome!r} is not one of {sorted(OUTCOMES)}")
        if self.outcome == "failed" and not self.failed_phase:
            raise ValueError("a failed run must name its failing phase")
        d = {k: v for k, v in self.__dict__.items() if v not in (None, "", {})}
        d.setdefault("phases_s", {})
        return d

    def finish(self, outcome: str, branch: RunsBranch) -> dict:
        self.outcome = outcome
        rec = self.record()
        month = rec["started_at"][:7]
        line = json.dumps(rec, sort_keys=True)

        def append(tree: Path):
            f = tree / "runs" / f"{month}.jsonl"
            f.parent.mkdir(parents=True, exist_ok=True)
            existing = f.read_text() if f.exists() else ""
            if any(json.loads(x).get("run_id") == self.run_id for x in existing.splitlines() if x.strip()):
                return None  # already recorded (a retried finish)
            f.write_text(existing + line + "\n")
            return f"run {self.run_id}: {outcome}"

        branch.update(append)
        return rec

    # ---- pending record, for shell use across processes -----------------------------------

    def save(self, path: Path = PENDING) -> None:
        path.write_text(json.dumps(self.__dict__))

    @classmethod
    def load(cls, path: Path = PENDING) -> "RunLog":
        return cls(**json.loads(path.read_text()))


def main(argv=None) -> int:
    from preflight import load_config
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start"); s.add_argument("--trigger", default="schedule"); s.add_argument("--platform", default="claude")
    p = sub.add_parser("phase"); p.add_argument("name"); p.add_argument("seconds", type=float)
    st = sub.add_parser("set"); st.add_argument("pairs", nargs="+", help="key=value (value parsed as JSON if possible)")
    f = sub.add_parser("finish"); f.add_argument("outcome"); f.add_argument("--live", action="store_true")
    f.add_argument("--remote", help="runs-branch remote (default: the harness repository from config.toml)")
    args = ap.parse_args(argv)
    if args.cmd == "start":
        RunLog.start(args.trigger, args.platform).save()
        return 0
    log = RunLog.load()
    if args.cmd == "phase":
        log.add(args.name, args.seconds)
    elif args.cmd == "set":
        for pair in args.pairs:
            k, _, v = pair.partition("=")
            try:
                v = json.loads(v)
            except json.JSONDecodeError:
                pass
            log.set(**{k: v})
    elif args.cmd == "finish":
        cfg = load_config()
        remote = args.remote or f"https://github.com/{cfg.get('harness_repo', '')}.git"
        branch = RunsBranch(remote, live=args.live)
        rec = log.finish(args.outcome, branch)
        print(json.dumps(rec, indent=2))
        for p in branch.planned:
            print(f"(dry run) would push: {p}", file=sys.stderr)
        PENDING.unlink(missing_ok=True)
        return 0
    log.save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
