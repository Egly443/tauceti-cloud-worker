"""Read Tau Ceti review scoreboards from a PR's issue comments.

A scoreboard is a comment containing `<!--tauceti-scoreboard-->` with a
`<!--tauceti-meta:v1 {json}-->` block. The newest one counts. Its `states` map gives each rubric's
durable state; as in TauCetiWorker (review_state.ledger_blocking), a rubric blocks unless it is
`green` or `stale` (a carried-forward approval). Older boards without `states` fall back to the
latest round's `runs` verdicts.

Like a contributor's TauCetiWorker, this reads every marked board: a contributor's account cannot
list the @TauCetiProject/reviewers team, so it cannot filter by signer.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

MARKER = "<!--tauceti-scoreboard-->"
META_RE = re.compile(r"<!--tauceti-meta:v1 (.*?)-->", re.S)
NON_BLOCKING = {"green", "stale"}


@dataclass
class Board:
    author: str
    created_at: str
    meta: dict

    @property
    def head_sha(self) -> str:
        return str(self.meta.get("head_sha") or "")


@dataclass
class Review:
    """What the newest board says about a PR at a given head."""

    status: str  # "none" | "old-head" | "approved" | "blocking" | "pending"
    blocking: list = field(default_factory=list)
    pending: list = field(default_factory=list)
    board: Board | None = None


def boards(comments: list) -> list[Board]:
    """Every parseable scoreboard, oldest first."""
    found = []
    for c in comments:
        body = c.get("body") or ""
        if MARKER not in body:
            continue
        match = META_RE.search(body)
        if not match:
            continue
        try:
            meta = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if meta.get("kind", "scoreboard") != "scoreboard":
            continue
        found.append(Board((c.get("user") or {}).get("login", ""), c.get("created_at", ""), meta))
    return sorted(found, key=lambda b: b.created_at)


def review(comments: list, head_sha: str) -> Review:
    """Classify the PR's review state at `head_sha`."""
    found = boards(comments)
    if not found:
        return Review("none")
    board = found[-1]
    if board.head_sha != head_sha:
        return Review("old-head", board=board)
    states = board.meta.get("states")
    if isinstance(states, dict) and states:
        blocking = sorted(r for r, s in states.items() if s not in NON_BLOCKING)
        pending = sorted(r for r, s in states.items() if s == "stale")
    else:  # older boards: the latest round's runs only
        runs = board.meta.get("runs") or []
        blocking = sorted({r["rubric"] for r in runs if r.get("verdict") != "approve"})
        pending = []
    if blocking:
        return Review("blocking", blocking=blocking, board=board)
    if pending:
        return Review("pending", pending=pending, board=board)
    return Review("approved", board=board)
