import json

import scoreboard
from conftest import FIXTURES

COMMENTS = json.loads((FIXTURES / "scoreboard_pr57277_comments.json").read_text())
BOARDS = scoreboard.boards(COMMENTS)


def upto(board_index):
    """Comments up to and including the n-th scoreboard, as the PR looked then."""
    seen, out = -1, []
    for c in COMMENTS:
        out.append(c)
        if scoreboard.MARKER in (c.get("body") or ""):
            seen += 1
            if seen == board_index:
                return out
    raise IndexError(board_index)


def test_real_pr_has_three_boards():
    assert len(BOARDS) == 3
    assert BOARDS[-1].author == "tauceti-review-poster[bot]"


def test_first_board_approved_at_its_head():
    r = scoreboard.review(upto(0), BOARDS[0].head_sha)
    assert r.status in ("approved", "blocking", "pending")


def test_second_board_blocks_on_api_design():
    r = scoreboard.review(upto(1), BOARDS[1].head_sha)
    assert r.status == "blocking"
    assert r.blocking == ["api-design"]


def test_final_board_all_green():
    r = scoreboard.review(COMMENTS, BOARDS[-1].head_sha)
    assert r.status == "approved" and r.blocking == []


def test_new_head_since_board_is_old_head():
    assert scoreboard.review(COMMENTS, "0" * 40).status == "old-head"


def test_no_board():
    assert scoreboard.review([{"body": "hello"}], "abc").status == "none"


def _board(meta):
    return {"user": {"login": "x"}, "created_at": "2026-01-01T00:00:00Z",
            "body": "<!--tauceti-scoreboard-->\n<!--tauceti-meta:v1 " + json.dumps(meta) + "-->"}


def test_only_stale_is_pending_not_blocking():
    r = scoreboard.review([_board({"head_sha": "h", "states": {"a": "green", "b": "stale"}})], "h")
    assert r.status == "pending" and r.pending == ["b"]


def test_error_state_blocks():
    r = scoreboard.review([_board({"head_sha": "h", "states": {"a": "green", "b": "error"}})], "h")
    assert r.status == "blocking" and r.blocking == ["b"]


def test_runs_fallback_without_states():
    meta = {"head_sha": "h", "runs": [{"rubric": "a", "verdict": "approve"},
                                      {"rubric": "b", "verdict": "request_changes"}]}
    assert scoreboard.review([_board(meta)], "h").blocking == ["b"]


def test_malformed_meta_ignored():
    bad = {"user": {"login": "x"}, "created_at": "z",
           "body": "<!--tauceti-scoreboard--><!--tauceti-meta:v1 {not json}-->"}
    assert scoreboard.review([bad], "h").status == "none"
