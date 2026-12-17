import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

import claims
import preflight
from claims import Claims
from ghrest import GitHub
from runsbranch import RunsBranch

T0 = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def remote(tmp_path):
    bare = tmp_path / "harness.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    return str(bare)


def fleet(remote, tmp_path, name, clock):
    return Claims(RunsBranch(remote, workdir=tmp_path / name), now=lambda: clock[0])


def test_claim_is_exclusive_until_released(remote, tmp_path):
    clock = [T0]
    a, b = fleet(remote, tmp_path, "a", clock), fleet(remote, tmp_path, "b", clock)
    assert a.claim("3.1", "run-a", ["lt_of_mpcSet_pos"])
    assert not b.claim("3.1", "run-b")
    assert b.claim("3.3", "run-b")
    assert a.release("3.1", "run-a")
    assert b.claim("3.1", "run-b")


def test_renewal_by_same_run_extends_expiry(remote, tmp_path):
    clock = [T0]
    a = fleet(remote, tmp_path, "a", clock)
    a.claim("3.1", "run-a", hours=1)
    clock[0] = T0 + timedelta(minutes=50)
    assert a.claim("3.1", "run-a", hours=1)
    [entry] = a.read()
    assert entry["expires_at"] == "2026-12-17T13:50:00Z" and entry["claimed_at"] == "2026-12-17T12:00:00Z"


def test_expired_claim_frees_target_and_is_dropped(remote, tmp_path):
    clock = [T0]
    a, b = fleet(remote, tmp_path, "a", clock), fleet(remote, tmp_path, "b", clock)
    a.claim("3.1", "run-a", hours=6)
    clock[0] = T0 + timedelta(hours=6, seconds=1)
    assert a.read() == []
    assert b.claim("3.1", "run-b")
    text = RunsBranch(remote, workdir=tmp_path / "c").read(claims.FILE)
    assert [c["run_id"] for c in json.loads(text)["claims"]] == ["run-b"]  # stale entry gone


def test_claim_tied_to_closed_pr_lapses(remote, tmp_path):
    clock = [T0]
    a = fleet(remote, tmp_path, "a", clock)
    a.claim("3.1", "run-a")
    assert a.attach("3.1", "run-a", 61600)
    assert [c["pr"] for c in a.read(open_prs={61600})] == [61600]
    assert a.read(open_prs={61574}) == []  # PR closed or merged
    assert a.read(open_prs=None) != []  # PR state unknown: keep until expiry


def test_concurrent_claims_one_wins(remote, tmp_path):
    clock = [T0]
    a, b = fleet(remote, tmp_path, "a", clock), fleet(remote, tmp_path, "b", clock)
    b.claim("seed", "run-b")  # make the branch exist
    original = b.branch.update

    def raced_update(change, attempts=4):
        # `a` claims 3.1 after b fetched but before b pushed
        def wrapped(tree, first=[True]):
            if first[0]:
                first[0] = False
                assert a.claim("3.1", "run-a")
            return change(tree)
        return original(wrapped, attempts)

    b.branch.update = raced_update
    assert not b.claim("3.1", "run-b")  # re-read after the rejected push: a holds it
    assert [c["run_id"] for c in a.read() if c["target"] == "3.1"] == ["run-a"]


def test_damaged_file_does_not_block(remote, tmp_path):
    clock = [T0]
    a = fleet(remote, tmp_path, "a", clock)
    a.branch.update(lambda tree: ((tree / claims.FILE).write_text("{not json"), "damage")[1])
    assert a.read() == []
    assert a.claim("3.1", "run-a")


def test_preflight_skips_target_claimed_by_another_run():
    cfg = preflight.load_config()
    held = [{"target": "3.1", "names": ["lt_of_mpcSet_pos"], "run_id": "run-x", "pr": None}]
    d = preflight.decide(cfg, GitHub(mode="replay"), "replay", read_claims=lambda open_prs: held)
    c31 = next(c for c in d.candidates if c["section"] == "3.1")
    assert not c31["available"] and "own fleet claim by run-x" in c31["taken_by"]
    assert d.job == "author" and "3.1" not in d.reason
