"""run.py: begin, end and giveup around a stand-in agent, with real git, claims and run log.

GitHub reads are replayed from fixtures; the verifier is a stand-in; pushes go to throwaway
local repositories. Nothing here touches the network.
"""

import json
import subprocess
import urllib.request

import pytest

import run
from claims import Claims
from runsbranch import RunsBranch

QP = """Quality pass:
- Q1 Mathlib duplicates: checked — none
- Q2 Tau Ceti duplicates, on main and in open PRs: checked — none
- Q3 Hypotheses: checked — all needed
- Q4 Section variables: n/a — none added
- Q5 Proofs of at most 50 lines: checked — 3 lines
"""


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, msg, files):
    for name, text in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", msg)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network used")
    monkeypatch.setattr(urllib.request, "urlopen", boom)


@pytest.fixture
def world(tmp_path, monkeypatch):
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
    commit(seed, "main", {
        "lean-toolchain": "leanprover/lean4:v4.37.0\n",
        "lake-manifest.json": json.dumps({"packages": [{"name": "mathlib", "rev": "b19a33db3379"}]}),
        "TauCeti/Combinatorics/Ramsey/MPCSet.lean": "theorem mpcRow_mono : True := trivial\n",
        "AGENTS.md": "# Working in Tau Ceti\n", ".github/pull_request_template.md": QP,
    })
    upstream, fork, runs_remote = tmp_path / "upstream.git", tmp_path / "fork.git", tmp_path / "harness.git"
    for bare in (upstream, fork):
        subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    subprocess.run(["git", "init", "-q", "--bare", str(runs_remote)], check=True)
    co = tmp_path / "TauCeti"
    subprocess.run(["git", "clone", "-q", str(fork), str(co)], check=True)
    git(co, "remote", "add", "upstream", str(upstream))
    verify_calls = []

    def fake_verify(checkout, work, selftest=False):
        verify_calls.append(selftest)
        rc = world_state["verify_rc"] if not selftest else world_state["selftest_rc"]
        head = git(checkout, "rev-parse", "HEAD")
        base = head if selftest else git(checkout, "merge-base", "HEAD", "upstream/main")
        status = {0: "success", 1: "failure"}.get(rc, "broken")
        outcome = {0: "verified", 1: "candidate-failed"}.get(rc, "broken")
        (work / "verify.json").write_text(json.dumps(
            {"status": status, "harness": {"outcome": outcome, "head": head, "base": base, "mode": "lazy"}}))
        return rc

    world_state = {"verify_rc": 0, "selftest_rc": 0}
    monkeypatch.setattr(run, "run_verify", fake_verify)
    return {"co": co, "fork": str(fork), "runs": str(runs_remote), "work": tmp_path / "work",
            "tmp": tmp_path, "verify_calls": verify_calls, "state": world_state}


def cli(w, step, *extra, work=None):
    return run.main([step, "--work", str(work or w["work"]), "--checkout", str(w["co"]), "--mode", "replay",
                     "--runs-remote", w["runs"], "--fork-remote", w["fork"], "--skip-prepare", *extra])


def runs_file(w, path):
    return RunsBranch(w["runs"], workdir=w["tmp"] / "reader").read(path)


def run_log(w):
    files = [p for p in [runs_file(w, f"runs/{m}.jsonl") for m in (run.RunLog.start().started_at[:7],)] if p]
    return [json.loads(x) for x in (files[0] if files else "").splitlines()]


def state(w):
    return json.loads((w["work"] / "run-state.json").read_text())


def agent_does_the_work(w, body=None):
    s = state(w)
    commit(w["co"], "feat: lt_of_mpcSet_pos", {"TauCeti/Combinatorics/Ramsey/MPCSet.lean":
                                                "theorem mpcRow_mono : True := trivial\ntheorem lt_of_mpcSet_pos : True := trivial\n"})
    (w["work"] / "pr-body.md").write_text(body if body is not None else f"Adds it.\n\nRoadmap: ArithmeticRamseyTheory\n\n{QP}")
    (w["work"] / "publish.json").write_text(json.dumps({
        "job": "author", "branch": s["branch"], "title": "feat: lt_of_mpcSet_pos", "body_file": "pr-body.md",
        "pr": None, "replies": []}))


# ---- begin -------------------------------------------------------------------------------


def test_begin_author(world):
    assert cli(world, "begin") == 0
    s = state(world)
    assert s["job"] == "author" and s["target"] == "3.1" and s["names"] == ["lt_of_mpcSet_pos"]
    assert s["branch"] == "claude/arithmeticramseytheory-3-1-lt-of-mpcset-pos"
    assert git(world["co"], "rev-parse", "--abbrev-ref", "HEAD") == s["branch"]
    assert git(world["co"], "rev-parse", "HEAD") == git(world["co"], "rev-parse", "upstream/main")
    digest = (world["work"] / "digest.md").read_text()
    assert "## Target 3.1" in digest and "None of them is declared on main yet." in digest
    [claim] = json.loads(runs_file(world, "claims.json"))["claims"]
    assert claim["target"] == "3.1" and claim["run_id"] == s["run_id"]
    assert json.loads(runs_file(world, "selftest.json")) == {"leanprover/lean4:v4.37.0@b19a33db3379": "ok"}


def test_selftest_runs_once_per_pin(world):
    cli(world, "begin")
    cli(world, "begin", work=world["tmp"] / "work2")
    assert world["verify_calls"] == [True]  # second run reused the cached result


def test_broken_selftest_stops_before_any_agent_time(world):
    world["state"]["selftest_rc"] = 2
    assert cli(world, "begin") == 2
    assert state(world)["outcome"] == "verify-broken"
    assert runs_file(world, "claims.json") is None  # nothing claimed
    assert git(world["co"], "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert json.loads(runs_file(world, "selftest.json"))["leanprover/lean4:v4.37.0@b19a33db3379"] == "broken"
    assert run_log(world)[-1]["outcome"] == "verify-broken"


def test_nothing_to_do(world, monkeypatch):
    real = run.decide

    def nothing(cfg, mode, claims):
        d = real(cfg, mode, claims)
        d.job, d.reason = "nothing", "2 own PRs open (max 2)"
        return d
    monkeypatch.setattr(run, "decide", nothing)
    assert cli(world, "begin") == 0
    assert state(world)["job"] == "nothing"
    assert run_log(world)[-1]["outcome"] == "nothing-to-do"
    assert world["verify_calls"] == []  # no self-test when there's no job


def test_lost_claim_race(world, monkeypatch):
    monkeypatch.setattr(Claims, "claim", lambda self, *a, **k: False)
    assert cli(world, "begin") == 0
    assert state(world)["job"] == "nothing" and "claimed by another run" in state(world)["note"]


def test_other_runs_claim_steers_preflight(world):
    Claims(RunsBranch(world["runs"], workdir=world["tmp"] / "other")).claim("3.1", "run-other", ["lt_of_mpcSet_pos"])
    cli(world, "begin")
    assert state(world)["target"] != "3.1"


# ---- end ---------------------------------------------------------------------------------


def test_end_publishes_dry_run_and_records(world):
    cli(world, "begin")
    agent_does_the_work(world)
    assert cli(world, "end") == 0
    s = state(world)
    assert s["outcome"] == "pr-opened"
    assert git(world["fork"], "rev-parse", s["branch"]) == git(world["co"], "rev-parse", "HEAD")  # pushed (local fork)
    rec = run_log(world)[-1]
    assert rec["outcome"] == "pr-opened" and rec["job"] == "author" and rec["target"] == "3.1 lt_of_mpcSet_pos"
    assert {"preflight", "digest", "agent", "verify", "publish"} <= set(rec["phases_s"])
    assert rec["notes"] == "dry run: nothing sent to GitHub"


def test_end_failed_verification_retries_then_gives_up(world):
    cli(world, "begin")
    agent_does_the_work(world)
    world["state"]["verify_rc"] = 1
    assert cli(world, "end") == 1
    assert cli(world, "end") == 1
    assert cli(world, "end") == 0  # third failure: gave up
    assert state(world)["outcome"] == "gave-up"
    assert json.loads(runs_file(world, "claims.json"))["claims"] == []  # claim released
    assert run_log(world)[-1]["outcome"] == "gave-up"
    with pytest.raises(subprocess.CalledProcessError):
        git(world["fork"], "rev-parse", "--verify", state(world)["branch"])  # never pushed


def test_end_broken_verifier_is_failed_at_verify(world):
    cli(world, "begin")
    agent_does_the_work(world)
    world["state"]["verify_rc"] = 2
    assert cli(world, "end") == 2
    rec = run_log(world)[-1]
    assert rec["outcome"] == "failed" and rec["failed_phase"] == "verify"


def test_end_refused_publish(world):
    cli(world, "begin")
    agent_does_the_work(world, body="no roadmap line here")
    assert cli(world, "end") == 3
    rec = run_log(world)[-1]
    assert rec["outcome"] == "failed" and rec["failed_phase"] == "publish"


def test_end_needs_publish_json(world):
    cli(world, "begin")
    assert cli(world, "end") == 2


def test_commit_after_verification_is_refused(world, monkeypatch):
    cli(world, "begin")
    agent_does_the_work(world)
    real_verify = run.run_verify

    def verify_then_sneak(checkout, work, selftest=False):
        rc = real_verify(checkout, work, selftest)
        commit(checkout, "sneaky", {"TauCeti/Combinatorics/Ramsey/MPCSet.lean": "-- changed after verify\n"})
        return rc
    monkeypatch.setattr(run, "run_verify", verify_then_sneak)
    assert cli(world, "end") == 3
    assert run_log(world)[-1]["failed_phase"] == "publish"


def test_giveup_releases_claim(world):
    cli(world, "begin")
    assert cli(world, "giveup", "--reason", "target already done") == 0
    assert json.loads(runs_file(world, "claims.json"))["claims"] == []
    rec = run_log(world)[-1]
    assert rec["outcome"] == "gave-up" and rec["notes"] == "target already done"
